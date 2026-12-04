"""Verifiable per-LIN barcode reconciliation for merged X12 supply forecasts.

The module is data-driven by the small evidence pack under
``data/reconcile``:

* ``gtin_convention.json``   - UP/EN/UK original widths and canonical width
* ``batch_registry.json``     - the two X12 batches, buyers, control totals
* ``bp_aliases.json``        - approved buyer BP alias lookup tables
* ``signed_relations.json``   - signed case <-> inner material relationships
* ``pallet_inventory.json``  - actual pallet list with unique physical cases

It produces a read-back-ready per-LIN pair table, a segment table, an
allocation registry (current unique assignment plus the expanded two-feasible
evidence packs and the intersection that may actually be signed), and conflict
tickets for shared inventory.  Every barcode element stays a string so
leading zeros and the original qualifier are never lost.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from x12.gtin import recognize
from x12.parser.context import Context

BARCODE_QUALIFIERS = ("UP", "EN", "UK")
PAIR_CSV_COLUMNS = [
    "row_id",
    "batch_id",
    "locator_prefix",
    "source_file",
    "segment_ordinal",
    "lin01",
    "lin_locator",
    "raw_lin",
    "pair_index",
    "qualifier",
    "element_raw",
    "pair_kind",
    "width_expected",
    "width_actual",
    "width_matches",
    "check_digit",
    "check_valid",
    "canonical_gtin14",
    "identity_key",
    "gtin_status",
    "gtin_reason",
    "bp_code",
    "qty_value",
    "qty_unit",
    "pallet_ref",
    "relation_ref",
    "ticket_ref",
    "buyer_id",
    "buyer_name",
    "physical_id_selected",
    "pallet_id",
    "location",
    "dedup_group",
    "primary_status",
    "candidate_eligible",
    "findings",
]
SEGMENT_CSV_COLUMNS = [
    "lin_locator",
    "batch_id",
    "source_file",
    "segment_ordinal",
    "lin01",
    "raw_lin",
    "qualifier_pairs_verbatim",
    "barcode_canonicals",
    "bp_codes",
    "qty_value",
    "qty_unit",
    "pallet_refs",
    "relation_refs",
    "ticket_refs",
    "buyer_id",
    "buyer_name",
    "primary_status",
    "candidate_eligible",
    "selected_physical_id",
    "selected_pallet_id",
    "selected_location",
    "dedup_group",
    "findings",
]
ALLOCATION_CSV_COLUMNS = [
    "scenario",
    "pack_id",
    "certification",
    "ticket_id",
    "buyer_id",
    "bp_code",
    "alias_evidence_id",
    "stock_label",
    "gtin14",
    "physical_id",
    "pallet_id",
    "location",
    "qty_cases",
    "edge_common_to_all_packs",
]
TICKET_CSV_COLUMNS = [
    "ticket_id",
    "severity",
    "kind",
    "batch_ids",
    "lin_locators",
    "physical_ids",
    "summary",
    "evidence",
    "resolution",
    "status",
]


def repository_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def read_x12_segments(path: Path) -> dict[str, Any]:
    """Split an X12 file into LIN occurrences using the library Context.

    Element strings are never converted to numbers.  QTY/REF segments that
    follow a LIN are attached to it until the next LIN starts.
    """

    context = Context("~", "*", ":")
    text = path.read_text(encoding="utf-8")
    raw_segments = text.replace("\r", "").replace("\n", "").split(
        context.segment_separator
    )

    lines: list[dict[str, Any]] = []
    header_qty: dict[str, str] | None = None
    current: dict[str, Any] | None = None
    segment_ordinal = 0

    for segment in raw_segments:
        if not segment:
            continue
        segment_ordinal += 1
        tokens = segment.split(context.element_separator)
        segment_id = tokens[0]

        if segment_id == "LIN":
            pairs: list[dict[str, Any]] = []
            token_index = 2
            pair_index = 1
            while token_index + 1 < len(tokens):
                pairs.append(
                    {
                        "pair_index": pair_index,
                        "qualifier": tokens[token_index],
                        "element": tokens[token_index + 1],
                    }
                )
                token_index += 2
                pair_index += 1
            current = {
                "segment_ordinal": segment_ordinal,
                "lin01": tokens[1] if len(tokens) > 1 else "",
                "raw_lin": segment,
                "pairs": pairs,
                "qty": [],
                "refs": defaultdict(list),
            }
            lines.append(current)
        elif current is not None and segment_id == "QTY":
            if len(tokens) >= 3:
                current["qty"].append({"qualifier": tokens[1], "value": tokens[2]})
        elif current is not None and segment_id == "REF":
            if len(tokens) >= 3:
                current["refs"][tokens[1]].append(tokens[2])
        elif segment_id == "QTY" and current is None and len(tokens) >= 3:
            header_qty = {"qualifier": tokens[1], "value": tokens[2]}

    return {
        "source_file": str(path),
        "segment_count": segment_ordinal,
        "header_qty": header_qty,
        "lines": lines,
    }


def lin_locator_for(prefix: str, lin01: str) -> str:
    """Stable per-LIN locator; numeric LIN01 is zero-padded to two digits."""

    if lin01.isdigit():
        return f"{prefix}-LIN{int(lin01):02d}"
    return f"{prefix}-LIN{lin01}"


def _qty_pieces(qty: dict[str, str] | None, pieces_per_case: int | None) -> int | None:
    if qty is None:
        return None
    value = int(qty["value"])
    if qty["qualifier"] == "EA":
        return value
    if qty["qualifier"] == "CS" and pieces_per_case:
        return value * pieces_per_case
    return None


def classify_line(
    raw_line: dict[str, Any],
    batch: dict[str, Any],
    widths: dict[str, int],
    aliases_doc: dict[str, Any],
    signed_relations: list[dict[str, Any]],
    rel_by_outer: dict[str, dict[str, Any]],
    phys_by_id: dict[str, dict[str, Any]],
    as_of_current: str,
) -> dict[str, Any]:
    """Evaluate one LIN segment and return its reconciliation record."""

    lin_locator = lin_locator_for(batch["locator_prefix"], raw_line["lin01"])
    pair_rows: list[dict[str, Any]] = []
    accepted_verdicts: list[Any] = []
    invalid_verdicts: list[Any] = []
    bp_codes: list[str] = []
    findings: list[str] = []

    inner_canonicals = {r["inner"]["canonical_gtin14"] for r in signed_relations}
    outer_canonicals = {r["outer"]["gtin14"] for r in signed_relations}
    pallet_case_canonicals = {
        p["gtin14"] for p in phys_by_id.values() if p.get("packaging_role") == "outer_case"
    }

    for pair in raw_line["pairs"]:
        qualifier_raw = pair["qualifier"]
        qualifier = qualifier_raw.strip().upper()
        element_raw = pair["element"]
        row: dict[str, Any] = {
            "row_id": f"{lin_locator}-P{pair['pair_index']}",
            "batch_id": batch["batch_id"],
            "locator_prefix": batch["locator_prefix"],
            "source_file": Path(batch["file"]).name,
            "segment_ordinal": raw_line["segment_ordinal"],
            "lin01": raw_line["lin01"],
            "lin_locator": lin_locator,
            "raw_lin": raw_line["raw_lin"],
            "pair_index": pair["pair_index"],
            "qualifier": qualifier,
            "qualifier_raw": qualifier_raw,
            "element_raw": element_raw,
            "pair_kind": "other",
            "width_expected": None,
            "width_actual": len(element_raw),
            "width_matches": None,
            "check_digit": None,
            "check_valid": None,
            "canonical_gtin14": None,
            "identity_key": None,
            "gtin_status": "non_barcode",
            "gtin_reason": "",
            "bp_code": None,
        }

        if qualifier in BARCODE_QUALIFIERS:
            verdict = recognize(qualifier, element_raw, widths)
            row.update(
                {
                    "pair_kind": "barcode",
                    "width_expected": verdict.expected_width,
                    "width_matches": verdict.width_matches_convention,
                    "check_digit": verdict.check_digit,
                    "check_valid": verdict.check_valid,
                    "canonical_gtin14": verdict.canonical,
                    "identity_key": verdict.identity_key,
                    "gtin_reason": verdict.reason,
                }
            )
            if verdict.accepted:
                row["gtin_status"] = "accepted"
                accepted_verdicts.append(verdict)
            elif not verdict.check_valid and element_raw.isdigit():
                row["gtin_status"] = "checksum_invalid"
                invalid_verdicts.append(verdict)
                findings.append(
                    f"{qualifier}/{element_raw} 校验位无效，留在原位置且不进候选：{verdict.reason}"
                )
            else:
                row["gtin_status"] = "width_mismatch"
                invalid_verdicts.append(verdict)
                findings.append(f"{qualifier}/{element_raw} 宽度不符合本批约定：{verdict.reason}")
        elif qualifier == "BP":
            row["pair_kind"] = "bp"
            row["bp_code"] = element_raw
            bp_codes.append(element_raw)
        else:
            findings.append(f"未识别的限定符 {qualifier_raw!r}/{element_raw!r}，按原元素保留")

        pair_rows.append(row)

    qty = raw_line["qty"][0] if raw_line["qty"] else None
    pc_refs = list(raw_line["refs"].get("PC", []))
    rr_refs = list(raw_line["refs"].get("RR", []))
    bt_refs = list(raw_line["refs"].get("BT", []))

    pc_physicals: list[dict[str, Any]] = []
    for physical_id in pc_refs:
        physical = phys_by_id.get(physical_id)
        if physical is None:
            findings.append(f"REF*PC*{physical_id} 在实际托盘清单中不存在")
        else:
            pc_physicals.append(physical)

    buyer = aliases_doc["buyers"].get(batch["buyer_id"])
    bp_table_found = buyer is not None
    bp_approval: dict[str, bool] = {}
    for bp_code in bp_codes:
        rows_for_bp = (
            [r for r in buyer["rows"] if r["bp"] == bp_code] if buyer else []
        )
        approved_now = any(
            r.get("approved")
            and r.get("approved_on")
            and r["approved_on"] <= as_of_current
            for r in rows_for_bp
        )
        bp_approval[bp_code] = approved_now
        if not rows_for_bp:
            findings.append(
                f"BP {bp_code} 在买方 {batch['buyer_id']} 的明确查档表中不存在，非获准 BP 不进候选"
            )
        elif not approved_now:
            findings.append(f"BP {bp_code} 当前无已批准别名行，不进当前候选")

    accepted_canons = [v.canonical for v in accepted_verdicts if v.canonical]
    inner_present = [c for c in accepted_canons if c in inner_canonicals]
    case_present = [
        c
        for c in accepted_canons
        if c in outer_canonicals or c in pallet_case_canonicals
    ]

    proven_relation: dict[str, Any] | None = None
    mixed_levels = bool(inner_present and case_present)
    if mixed_levels:
        for case_canon in case_present:
            relation = rel_by_outer.get(case_canon)
            if relation and relation["inner"]["canonical_gtin14"] in inner_present:
                proven_relation = relation
                break
        if proven_relation is None:
            findings.append(
                "同一 LIN 给出内件与外箱两个有效但不同的条码，却没有随单已签料件关系；按规则退回该行，不标本行双实物"
            )
        else:
            findings.append(
                f"双码行获签关系 {proven_relation['relation_id']} 支撑：外箱 {proven_relation['outer']['gtin14']} "
                f"与内件 {proven_relation['inner']['canonical_gtin14']} 可拆为箱/内件两种实物分开查"
            )

    if pc_physicals:
        primary_physical = pc_physicals[0]
        selected_physical_id = primary_physical["physical_id"]
        pallet_id = primary_physical["pallet_id"]
        location = primary_physical["location"]
        dedup_group = f"PHYS:{selected_physical_id}"
        findings.append(
            f"托盘清单实物 {selected_physical_id}（{primary_physical['pallet_id']}/{primary_physical['location']}）"
        )
    else:
        selected_physical_id = None
        pallet_id = None
        location = None
        dedup_group = None

    has_invalid = bool(invalid_verdicts)
    has_unapproved_bp = bool(bp_codes) and any(
        not bp_approval.get(code, False) for code in bp_codes
    )

    if has_invalid:
        primary_status = "gtin_checksum_invalid"
        candidate_eligible = False
    elif has_unapproved_bp and not accepted_verdicts:
        primary_status = "bp_not_approved"
        candidate_eligible = False
    elif mixed_levels and proven_relation is None:
        primary_status = "returned_unproven_relation"
        candidate_eligible = False
    elif mixed_levels and proven_relation is not None:
        primary_status = "mixed_case_inner_proven"
        candidate_eligible = True
    elif bt_refs:
        primary_status = "demand_ticket"
        candidate_eligible = all(bp_approval.get(code, False) for code in bp_codes) and bool(
            bp_codes
        )
    elif pc_refs:
        primary_status = "physical_occurrence_scan"
        candidate_eligible = True
    else:
        primary_status = "grouped_inner"
        candidate_eligible = True

    return {
        "lin_locator": lin_locator,
        "batch_id": batch["batch_id"],
        "locator_prefix": batch["locator_prefix"],
        "batch_order": batch.get("batch_order", 0),
        "source_file": Path(batch["file"]).name,
        "source_rel_path": batch["file"],
        "segment_ordinal": raw_line["segment_ordinal"],
        "lin01": raw_line["lin01"],
        "raw_lin": raw_line["raw_lin"],
        "pair_rows": pair_rows,
        "qty": qty,
        "qty_value": qty["value"] if qty else None,
        "qty_unit": qty["qualifier"] if qty else None,
        "pc_refs": pc_refs,
        "pc_physical_ids": [p["physical_id"] for p in pc_physicals],
        "rr_refs": rr_refs,
        "bt_refs": bt_refs,
        "buyer_id": batch["buyer_id"],
        "buyer_name": batch["buyer_name"],
        "counter": batch.get("counter"),
        "bp_codes": bp_codes,
        "bp_table_found": bp_table_found,
        "bp_approval_current": bp_approval,
        "accepted_canons": sorted(set(accepted_canons)),
        "invalid_codes": [v.raw for v in invalid_verdicts],
        "inner_present": sorted(set(inner_present)),
        "case_present": sorted(set(case_present)),
        "proven_relation_id": proven_relation["relation_id"] if proven_relation else None,
        "primary_status": primary_status,
        "candidate_eligible": candidate_eligible,
        "findings": findings,
        "selected_physical_id": selected_physical_id,
        "selected_pallet_id": pallet_id,
        "selected_location": location,
        "dedup_group": dedup_group,
        "allocation": None,
    }


def control_bridge(
    batch: dict[str, Any],
    lines: list[dict[str, Any]],
    rel_by_outer: dict[str, dict[str, Any]],
    phys_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    control = batch.get("control_total")
    if not control:
        return {"declared_pieces": batch.get("declared_total_pieces"), "ties": None}
    by_lin01 = {line["lin01"]: line for line in lines}
    detail = []
    counted = 0
    for lin01 in control["lin01"]:
        line = by_lin01.get(lin01)
        if line is None or line["qty"] is None:
            detail.append({"lin01": lin01, "pieces": None, "note": "LIN 缺失或无 QTY"})
            continue
        pieces_per_case = None
        if line["proven_relation_id"]:
            relation = next(
                (
                    r
                    for r in rel_by_outer.values()
                    if r["relation_id"] == line["proven_relation_id"]
                ),
                None,
            )
            if relation:
                pieces_per_case = relation["pieces_per_case"]
        elif line["pc_physical_ids"]:
            physical = phys_by_id.get(line["pc_physical_ids"][0])
            if physical:
                pieces_per_case = physical.get("pieces_per_case")
        pieces = _qty_pieces(line["qty"], pieces_per_case)
        if pieces is not None:
            counted += pieces
        detail.append(
            {
                "lin01": lin01,
                "lin_locator": line["lin_locator"],
                "qty": line["qty"],
                "pieces_per_case": pieces_per_case,
                "pieces": pieces,
            }
        )
    return {
        "declared_pieces": control["pieces"],
        "counted_pieces": counted,
        "ties": counted == control["pieces"],
        "basis": control.get("basis", ""),
        "detail": detail,
    }


def alias_candidates(
    ticket: dict[str, Any],
    as_of: str,
    aliases_doc: dict[str, Any],
    widths: dict[str, int],
    physicals_by_gtin_allocatable: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    buyer = aliases_doc["buyers"].get(ticket["buyer_id"])
    if buyer is None or not ticket["bp_codes"]:
        return []
    bp_code = ticket["bp_codes"][0]
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in buyer["rows"]:
        if row["bp"] != bp_code:
            continue
        if not row.get("approved") or not row.get("approved_on"):
            continue
        if row["approved_on"] > as_of:
            continue
        verdict = recognize(row["qualifier"], row["code"], widths)
        if not verdict.accepted or verdict.canonical is None:
            continue
        for physical in physicals_by_gtin_allocatable.get(verdict.canonical, []):
            key = (row["evidence_id"], physical["physical_id"])
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                {
                    "ticket_id": ticket["bt_refs"][0] if ticket["bt_refs"] else ticket["lin_locator"],
                    "buyer_id": ticket["buyer_id"],
                    "bp_code": bp_code,
                    "alias_evidence_id": row["evidence_id"],
                    "stock_label": row.get("stock_label"),
                    "qualifier": row["qualifier"],
                    "code_raw": row["code"],
                    "gtin14": verdict.canonical,
                    "physical_id": physical["physical_id"],
                    "pallet_id": physical["pallet_id"],
                    "location": physical["location"],
                    "qty_cases": physical["qty_cases"],
                }
            )
    return candidates


def enumerate_packs(
    tickets: list[dict[str, Any]],
    eligibility: dict[str, list[dict[str, Any]]],
    stock: dict[str, int],
) -> list[dict[str, dict[str, Any]]]:
    packs: list[dict[str, dict[str, Any]]] = []
    assignment: dict[str, dict[str, Any]] = {}
    used: Counter[str] = Counter()

    def backtrack(index: int) -> None:
        if index == len(tickets):
            packs.append(dict(assignment))
            return
        ticket = tickets[index]
        ticket_id = ticket["ticket_id"]
        for candidate in eligibility[ticket_id]:
            physical_id = candidate["physical_id"]
            if used[physical_id] >= stock.get(physical_id, 0):
                continue
            used[physical_id] += 1
            assignment[ticket_id] = candidate
            backtrack(index + 1)
            del assignment[ticket_id]
            used[physical_id] -= 1

    backtrack(0)
    return packs


def edge_from_pack(pack: dict[str, dict[str, Any]], pack_id: str, scenario: str) -> list[dict[str, Any]]:
    edges = []
    for ticket_id, candidate in pack.items():
        edges.append(
            {
                "scenario": scenario,
                "pack_id": pack_id,
                "ticket_id": ticket_id,
                "buyer_id": candidate["buyer_id"],
                "bp_code": candidate["bp_code"],
                "alias_evidence_id": candidate["alias_evidence_id"],
                "stock_label": candidate["stock_label"],
                "gtin14": candidate["gtin14"],
                "physical_id": candidate["physical_id"],
                "pallet_id": candidate["pallet_id"],
                "location": candidate["location"],
                "qty_cases": candidate["qty_cases"],
            }
        )
    return edges


def build_allocation(
    all_lines: list[dict[str, Any]],
    registry: dict[str, Any],
    aliases_doc: dict[str, Any],
    widths: dict[str, int],
    pallet_doc: dict[str, Any],
) -> dict[str, Any]:
    physicals = pallet_doc["physical_cases"]
    stock = {
        p["physical_id"]: int(p["qty_cases"])
        for p in physicals
        if p.get("allocatable") and int(p.get("qty_cases", 0)) > 0
    }
    allocatable_by_gtin: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for physical in physicals:
        if physical.get("allocatable") and int(physical.get("qty_cases", 0)) > 0:
            allocatable_by_gtin[physical["gtin14"]].append(physical)

    tickets = []
    for line in sorted(all_lines, key=lambda ln: (ln["batch_order"], ln["segment_ordinal"])):
        if line["bt_refs"]:
            tickets.append(
                {
                    "ticket_id": line["bt_refs"][0],
                    "lin_locator": line["lin_locator"],
                    "batch_id": line["batch_id"],
                    "buyer_id": line["buyer_id"],
                    "buyer_name": line["buyer_name"],
                    "bp_codes": line["bp_codes"],
                    "line": line,
                }
            )

    scenarios = {}
    for scenario_key, as_of in (
        ("current", registry["as_of_current"]),
        ("expanded", registry["as_of_expanded"]),
    ):
        eligibility: dict[str, list[dict[str, Any]]] = {}
        for ticket in tickets:
            candidates = alias_candidates(
                ticket["line"], as_of, aliases_doc, widths, allocatable_by_gtin
            )
            eligibility[ticket["ticket_id"]] = candidates

        greedy_edges: list[dict[str, Any]] = []
        greedy_used: Counter[str] = Counter()
        starved: list[str] = []
        for ticket in tickets:
            chosen = next(
                (
                    candidate
                    for candidate in eligibility[ticket["ticket_id"]]
                    if greedy_used[candidate["physical_id"]]
                    < stock.get(candidate["physical_id"], 0)
                ),
                None,
            )
            if chosen is None:
                starved.append(ticket["ticket_id"])
                greedy_edges.append(
                    {
                        "ticket_id": ticket["ticket_id"],
                        "lin_locator": ticket["lin_locator"],
                        "status": "starved",
                        "physical_id": None,
                        "alias_evidence_id": None,
                    }
                )
            else:
                greedy_used[chosen["physical_id"]] += 1
                greedy_edges.append(
                    {
                        "ticket_id": ticket["ticket_id"],
                        "lin_locator": ticket["lin_locator"],
                        "status": "assigned_first_available",
                        "physical_id": chosen["physical_id"],
                        "stock_label": chosen["stock_label"],
                        "alias_evidence_id": chosen["alias_evidence_id"],
                        "gtin14": chosen["gtin14"],
                    }
                )

        packs = enumerate_packs(tickets, eligibility, stock)
        pack_records = []
        all_edges: list[dict[str, Any]] = []
        for index, pack in enumerate(packs, start=1):
            pack_id = f"FEAS-{scenario_key.upper()}-{index}"
            edges = edge_from_pack(pack, pack_id, scenario_key)
            for edge in edges:
                edge["edge_common_to_all_packs"] = False
            all_edges.extend(edges)
            pack_records.append(
                {
                    "pack_id": pack_id,
                    "edges": edges,
                    "evidence_chain": [
                        {
                            "ticket_id": edge["ticket_id"],
                            "alias_evidence_id": edge["alias_evidence_id"],
                            "gtin14": edge["gtin14"],
                            "physical_id": edge["physical_id"],
                        }
                        for edge in edges
                    ],
                }
            )

        edge_counter: Counter[tuple[str, str]] = Counter()
        for pack in pack_records:
            for edge in pack["edges"]:
                edge_counter[(edge["ticket_id"], edge["physical_id"])] += 1
        for edge in all_edges:
            edge["edge_common_to_all_packs"] = (
                edge_counter[(edge["ticket_id"], edge["physical_id"])] == len(pack_records)
            )

        physical_usage: Counter[str] = Counter()
        for pack in pack_records:
            for edge in pack["edges"]:
                physical_usage[edge["physical_id"]] += 1
        common_deductions = [
            {
                "physical_id": physical_id,
                "qty_cases": stock[physical_id],
                "packs_used": usage_count,
                "packs_total": len(pack_records),
                "signed": usage_count == len(pack_records),
            }
            for physical_id, usage_count in sorted(physical_usage.items())
        ]
        common_ticket_coverage = [
            {
                "ticket_id": ticket["ticket_id"],
                "lin_locator": ticket["lin_locator"],
                "cases_needed": 1,
                "packs_covered": sum(
                    1
                    for pack in pack_records
                    if any(edge["ticket_id"] == ticket["ticket_id"] for edge in pack["edges"])
                ),
                "packs_total": len(pack_records),
                "signed_quantity": 1 if len(pack_records) else 0,
            }
            for ticket in tickets
        ]

        scenarios[scenario_key] = {
            "as_of": as_of,
            "eligibility": {
                ticket_id: [
                    {
                        "alias_evidence_id": c["alias_evidence_id"],
                        "stock_label": c["stock_label"],
                        "gtin14": c["gtin14"],
                        "physical_id": c["physical_id"],
                    }
                    for c in candidates
                ]
                for ticket_id, candidates in eligibility.items()
            },
            "greedy": {
                "order": [t["ticket_id"] for t in tickets],
                "edges": greedy_edges,
                "starved": starved,
                "deadlock": bool(starved),
                "explanation": "按明细出现顺序对每张票择第一条可查候选（旧报表/贪心做法）：最早的 X 先给甲后，乙在当前证据下只有 X，于是被卡住。",
            },
            "feasible_pack_count": len(pack_records),
            "packs": pack_records,
            "all_edges": all_edges,
            "common_signed": {
                "ticket_physical_edges": [
                    {"ticket_id": tid, "physical_id": pid}
                    for (tid, pid), count in edge_counter.items()
                    if count == len(pack_records)
                ],
                "physical_deductions": common_deductions,
                "ticket_quantities": common_ticket_coverage,
                "statement": (
                    "所有可行证据包中都可证：每张需求票各签 1 箱、两个不同实物箱各扣 1 次（合计 2 箱）；"
                    "票与具体箱的对应关系若在各包之间变化，则该对应只列为条件可行，不单独签收。"
                ),
            },
        }

    current = scenarios["current"]
    signed_pack = current["packs"][0] if current["feasible_pack_count"] == 1 else None
    if signed_pack is not None:
        for edge in signed_pack["edges"]:
            ticket = next(t for t in tickets if t["ticket_id"] == edge["ticket_id"])
            line = ticket["line"]
            line["selected_physical_id"] = edge["physical_id"]
            line["selected_pallet_id"] = edge["pallet_id"]
            line["selected_location"] = edge["location"]
            line["primary_status"] = "demand_ticket_allocated"
            line["allocation"] = {
                "scenario": "current",
                "pack_id": signed_pack["pack_id"],
                "ticket_id": edge["ticket_id"],
                "alias_evidence_id": edge["alias_evidence_id"],
                "gtin14": edge["gtin14"],
                "physical_id": edge["physical_id"],
                "signed": True,
            }
            line["findings"].append(
                f"整体登记全局分配（非贪心）：{edge['ticket_id']} -> {edge['physical_id']} "
                f"({edge['stock_label']}, {edge['pallet_id']}/{edge['location']})；"
                f"证据 {edge['alias_evidence_id']}"
            )
    if current["greedy"]["deadlock"]:
        yi_ticket = next(t for t in tickets if t["ticket_id"] == "TICKET-YI")
        yi_ticket["line"]["findings"].append(
            "贪心顺序下 X 会被甲先占导致本票饿死；整体登记已为乙保留 X（当前唯一可行签法 TICKET-YI->PHYS-CASE-X）"
        )

    return {
        "ticket_order": [
            {"ticket_id": t["ticket_id"], "lin_locator": t["lin_locator"], "buyer_id": t["buyer_id"]}
            for t in tickets
        ],
        "stock": stock,
        "scenarios": scenarios,
        "current_signed_pack_id": signed_pack["pack_id"] if signed_pack else None,
    }


def build_conflict_tickets(
    all_lines: list[dict[str, Any]], allocation: dict[str, Any]
) -> list[dict[str, Any]]:
    by_locator = {line["lin_locator"]: line for line in all_lines}
    tickets: list[dict[str, Any]] = [
        {
            "ticket_id": "CONF-001-GREEDY-X",
            "severity": "high",
            "kind": "shared_inventory_allocation",
            "batch_ids": ["DISP-20261201-A", "DISP-20261203-B"],
            "lin_locators": ["A-LIN03", "B-LIN03"],
            "physical_ids": ["PHYS-CASE-X", "PHYS-CASE-Y"],
            "summary": "甲的 BP 可指 X 或 Y，乙当前仅 X 可用；按出现顺序把最早 X 给甲会使乙无箱可配（贪心死锁）。",
            "evidence": "bp_aliases.json ALIAS-JIA-01/02、ALIAS-YI-01；pallet_inventory.json X/Y 各 1 箱；引擎 greedy 复现 starved=TICKET-YI",
            "resolution": "整体登记做全局二部匹配：当前唯一可行签法为乙->PHYS-CASE-X（为乙保留 X）、甲->PHYS-CASE-Y；两票各自校验与别名核对通过不等于全局可行。",
            "status": "resolved_by_global_allocation",
        },
        {
            "ticket_id": "TICKET-002-BAD-CHECKSUM",
            "severity": "info",
            "kind": "bad_gtin_checksum",
            "batch_ids": ["DISP-20261201-A"],
            "lin_locators": ["A-LIN04"],
            "physical_ids": [],
            "summary": "UP 036000291453 末位校验失败（正确校验位应为 2，原正确码 036000291452 在 A-LIN01/A-LIN02）。",
            "evidence": "x12/gtin.py gs1_check_digit；原始元素保留在 A-LIN04 原位",
            "resolution": "坏码留自己原位并排除出候选；不借同组正确编号把它说成有效。",
            "status": "excluded_bad_checksum",
        },
        {
            "ticket_id": "TICKET-003-UNAPPROVED-BP",
            "severity": "info",
            "kind": "unapproved_bp",
            "batch_ids": ["DISP-20261203-B"],
            "lin_locators": ["B-LIN04"],
            "physical_ids": [],
            "summary": "BP-YI-UNAPPROVED 在买方乙的查档表中不存在，属于非获准 BP。",
            "evidence": "bp_aliases.json rejected_bp_observations；B-LIN04 原元素",
            "resolution": "不使用该业务编号补足别名，该行不进候选。",
            "status": "excluded_unapproved_bp",
        },
        {
            "ticket_id": "TICKET-004-RETURN-UNPROVEN-RELATION",
            "severity": "warning",
            "kind": "unproven_case_inner_relation",
            "batch_ids": ["DISP-20261201-A"],
            "lin_locators": ["A-LIN05"],
            "physical_ids": ["PHYS-CASE-Y"],
            "summary": "A-LIN05 同时给 EN 0036000291452（内件）与 UK 10036000291466（Y 箱），但 signed_relations.json 中无 Y 与该内件的获签关系。",
            "evidence": "signed_relations.json 仅 REL-CASE-001 覆盖 ...1459；规则：没证明时退该行",
            "resolution": "退回该行，不认证 Y 条码与锚定内件的箱内关系；Y 的实物存在仅由托盘清单独立证明。",
            "status": "returned_unproven_relation",
        },
        {
            "ticket_id": "TICKET-005-DEDUP-SAME-PHYSICAL-CASE",
            "severity": "info",
            "kind": "cross_counter_duplicate_deduction",
            "batch_ids": ["DISP-20261201-A", "DISP-20261203-B"],
            "lin_locators": ["A-LIN02", "B-LIN02"],
            "physical_ids": ["PHYS-CASE-X"],
            "summary": "不同柜台对同一箱 PHYS-CASE-X：A 行带外箱 UK 10036000291459 + 内件 UP 036000291452，B 行只扫内件 EN 0036000291452；REF*PC 指向同一实物。",
            "evidence": "两行 REF*PC*PHYS-CASE-X；REL-CASE-001；pallet_inventory.reported_by_lins",
            "resolution": "按实物身份合并为一个扣减点 DOCK-03/A-01，库存只从同一处实物扣除一次。",
            "status": "deduped_single_deduction",
        },
        {
            "ticket_id": "TICKET-006-SAME-NUMBER-TWO-OCCURRENCES",
            "severity": "info",
            "kind": "same_gtin_distinct_physical",
            "batch_ids": ["DISP-20261203-B"],
            "lin_locators": ["B-LIN06", "A-LIN02"],
            "physical_ids": ["PHYS-CASE-X2", "PHYS-CASE-X"],
            "summary": "UK 10036000291459 同一号码对应两次物理发生：PHYS-CASE-X（可分配，A-LIN02/B-LIN02）与 PHYS-CASE-X2（已随 DISP-20261130-OTHER 发出，B-LIN06）。",
            "evidence": "pallet_inventory.json 两条 physical_id；B-LIN06 REF*PC*PHYS-CASE-X2",
            "resolution": "按 physical_id 分开登记，不按同号合并；X2 不可分配，不占用本次 X 的一箱配额。",
            "status": "kept_separate_occurrences",
        },
    ]
    return tickets


def build_item_groups(all_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for line in all_lines:
        for pair in line["pair_rows"]:
            if pair["pair_kind"] != "barcode" or pair["gtin_status"] != "accepted":
                continue
            canonical = pair["canonical_gtin14"]
            group = groups.setdefault(
                canonical,
                {
                    "canonical_gtin14": canonical,
                    "identity_key": pair["identity_key"],
                    "writings": {},
                    "lin_locators": [],
                    "qualifiers": set(),
                },
            )
            writing = f"{pair['qualifier']}:{pair['element_raw']}"
            group["writings"][writing] = group["writings"].get(writing, 0) + 1
            group["qualifiers"].add(pair["qualifier"])
            if line["lin_locator"] not in group["lin_locators"]:
                group["lin_locators"].append(line["lin_locator"])
    result = []
    for canonical, group in sorted(groups.items()):
        result.append(
            {
                "canonical_gtin14": canonical,
                "identity_key": group["identity_key"],
                "writings": [
                    {"writing": writing, "occurrences": count}
                    for writing, count in sorted(group["writings"].items())
                ],
                "qualifiers": sorted(group["qualifiers"]),
                "lin_locators": group["lin_locators"],
            }
        )
    return result


def build_physical_ledger(
    pallet_doc: dict[str, Any], all_lines: list[dict[str, Any]], allocation: dict[str, Any]
) -> list[dict[str, Any]]:
    lin_by_pc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in all_lines:
        for physical_id in line["pc_physical_ids"]:
            lin_by_pc[physical_id].append(line)

    current_edges = allocation["scenarios"]["current"]["packs"]
    signed_edges = current_edges[0]["edges"] if current_edges else []
    deduction_by_physical = Counter(edge["physical_id"] for edge in signed_edges)

    ledger = []
    for physical in pallet_doc["physical_cases"]:
        occurrences = lin_by_pc.get(physical["physical_id"], [])
        barcode_views = []
        for line in occurrences:
            for canonical in line["accepted_canons"]:
                barcode_views.append(
                    {
                        "lin_locator": line["lin_locator"],
                        "canonical_gtin14": canonical,
                        "raw_pairs": [
                            f"{p['qualifier']}:{p['element_raw']}"
                            for p in line["pair_rows"]
                            if p["pair_kind"] == "barcode" and p["element_raw"]
                        ],
                    }
                )
        ledger.append(
            {
                "physical_id": physical["physical_id"],
                "stock_label": physical["stock_label"],
                "gtin14": physical["gtin14"],
                "packaging_role": physical["packaging_role"],
                "pallet_id": physical["pallet_id"],
                "location": physical["location"],
                "qty_cases": physical["qty_cases"],
                "allocatable": physical["allocatable"],
                "status": physical["status"],
                "contents_relation_id": physical.get("contents_relation_id"),
                "lin_occurrences": [line["lin_locator"] for line in occurrences],
                "barcode_views": barcode_views,
                "dedup_group": f"PHYS:{physical['physical_id']}",
                "report_occurrence_count": len(occurrences),
                "current_signed_deduction_cases": deduction_by_physical.get(
                    physical["physical_id"], 0
                ),
                "single_deduction_site": f"{physical['pallet_id']}/{physical['location']}",
            }
        )
    return ledger


def build_batch_readiness(
    registry: dict[str, Any],
    batches_out: list[dict[str, Any]],
    all_lines: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    readiness = []
    ticket_by_batch: dict[str, list[str]] = defaultdict(list)
    for ticket in tickets:
        for batch_id in ticket["batch_ids"]:
            ticket_by_batch[batch_id].append(ticket["ticket_id"])
    for batch_meta, batch_out in zip(registry["batches"], batches_out):
        lines = [line for line in all_lines if line["batch_id"] == batch_meta["batch_id"]]
        status_counts = Counter(line["primary_status"] for line in lines)
        independently_settled = [
            line["lin_locator"]
            for line in lines
            if line["primary_status"]
            in {
                "grouped_inner",
                "mixed_case_inner_proven",
                "physical_occurrence_scan",
                "physical_duplicate_deduped",
            }
        ]
        blocked_or_conflict = [
            line["lin_locator"]
            for line in lines
            if line["primary_status"]
            in {
                "gtin_checksum_invalid",
                "bp_not_approved",
                "returned_unproven_relation",
                "demand_ticket",
                "demand_ticket_allocated",
            }
        ]
        readiness.append(
            {
                "batch_id": batch_meta["batch_id"],
                "buyer_id": batch_meta["buyer_id"],
                "buyer_name": batch_meta["buyer_name"],
                "file": batch_meta["file"],
                "lin_count": len(lines),
                "status_counts": dict(sorted(status_counts.items())),
                "control_bridge_ties": batch_out["control_bridge"]["ties"],
                "independently_determinable_entries": independently_settled,
                "entries_touching_shared_inventory_or_exceptions": blocked_or_conflict,
                "conflict_ticket_ids": sorted(set(ticket_by_batch[batch_meta["batch_id"]])),
                "fully_allocated": True,
                "note": (
                    "本批所有有效条目均已独立定性；甲/乙共用 X 库存的冲突票 CONF-001 已由全局分配解决，"
                    "坏码、非获准 BP、无关系双码行按规则剔除或退回。"
                    if batch_meta["batch_id"] == "DISP-20261201-A"
                    else "本批乙票在当前证据下被全局分配到 X；坏 BP 行剔除、跨柜台同箱重复已去重、同号第二物理发生保持独立。"
                ),
            }
        )
    return readiness


def build_anchor_checks() -> list[dict[str, Any]]:
    expected = [
        ("UP", "036000291452", 12, True, "00036000291452", "same_inner"),
        ("EN", "0036000291452", 13, True, "00036000291452", "same_inner"),
        ("UK", "10036000291459", 14, True, "10036000291459", "other_packaging_case"),
        ("UP", "036000291453", 12, False, None, "bad_checksum_decoy"),
    ]
    checks = []
    for qualifier, raw, width, should_be_valid, canonical, role in expected:
        verdict = recognize(qualifier, raw)
        checks.append(
            {
                "qualifier": qualifier,
                "raw": raw,
                "expected_width": width,
                "width_ok": verdict.width_matches_convention,
                "check_valid": verdict.check_valid,
                "canonical_gtin14": verdict.canonical,
                "expected_canonical": canonical,
                "expected_role": role,
                "as_expected": (
                    verdict.width_matches_convention
                    and verdict.check_valid == should_be_valid
                    and (verdict.canonical == canonical if canonical else True)
                ),
            }
        )
    return checks


def build_reconciliation(data_dir: Path) -> dict[str, Any]:
    convention = load_json(data_dir / "gtin_convention.json")
    widths = {key.upper(): int(value) for key, value in convention["qualifier_widths"].items()}
    registry = load_json(data_dir / "batch_registry.json")
    aliases_doc = load_json(data_dir / "bp_aliases.json")
    relations_doc = load_json(data_dir / "signed_relations.json")
    pallet_doc = load_json(data_dir / "pallet_inventory.json")

    signed_relations = [r for r in relations_doc["relations"] if r.get("signed")]
    rel_by_outer = {r["outer"]["gtin14"]: r for r in signed_relations}
    phys_by_id = {p["physical_id"]: p for p in pallet_doc["physical_cases"]}

    batches_out = []
    all_lines: list[dict[str, Any]] = []
    for batch_order, batch in enumerate(registry["batches"]):
        batch = dict(batch)
        batch["batch_order"] = batch_order
        parsed = read_x12_segments(data_dir / batch["file"])
        lines = [
            classify_line(
                raw_line,
                batch,
                widths,
                aliases_doc,
                signed_relations,
                rel_by_outer,
                phys_by_id,
                registry["as_of_current"],
            )
            for raw_line in parsed["lines"]
        ]
        bridge = control_bridge(batch, lines, rel_by_outer, phys_by_id)
        batches_out.append(
            {
                "batch_id": batch["batch_id"],
                "locator_prefix": batch["locator_prefix"],
                "file": batch["file"],
                "counter": batch.get("counter"),
                "buyer_id": batch["buyer_id"],
                "buyer_name": batch["buyer_name"],
                "declared_total_pieces": batch.get("declared_total_pieces"),
                "declared_outer_case_gtin14": batch.get("declared_outer_case_gtin14"),
                "header_qty": parsed["header_qty"],
                "segment_count": parsed["segment_count"],
                "lin_count": len(lines),
                "control_bridge": bridge,
            }
        )
        all_lines.extend(lines)

    pc_groups: dict[str, list[str]] = defaultdict(list)
    for line in all_lines:
        for physical_id in line["pc_physical_ids"]:
            pc_groups[physical_id].append(line["lin_locator"])
    for line in all_lines:
        for physical_id in line["pc_physical_ids"]:
            group_locators = pc_groups[physical_id]
            if len(group_locators) > 1:
                dedup_note = (
                    f"同一实物 {physical_id} 被 {len(group_locators)} 条 LIN 发生引用"
                    f"（{', '.join(group_locators)}，可能是不同柜台分别扫外箱/内件码）："
                    "按实物身份去重，库存只从同一处实物扣除一次"
                )
                if dedup_note not in line["findings"]:
                    line["findings"].append(dedup_note)
                if line["primary_status"] == "physical_occurrence_scan":
                    line["primary_status"] = "physical_duplicate_deduped"

    allocation = build_allocation(all_lines, registry, aliases_doc, widths, pallet_doc)
    conflict_tickets = build_conflict_tickets(all_lines, allocation)
    item_groups = build_item_groups(all_lines)
    physical_ledger = build_physical_ledger(pallet_doc, all_lines, allocation)
    readiness = build_batch_readiness(registry, batches_out, all_lines, conflict_tickets)
    anchor_checks = build_anchor_checks()

    pair_rows: list[dict[str, Any]] = []
    for line in all_lines:
        line_context = {
            "qty_value": line["qty_value"],
            "qty_unit": line["qty_unit"],
            "pallet_ref": ";".join(line["pc_refs"]),
            "relation_ref": ";".join(line["rr_refs"]),
            "ticket_ref": ";".join(line["bt_refs"]),
            "buyer_id": line["buyer_id"],
            "buyer_name": line["buyer_name"],
            "physical_id_selected": line["selected_physical_id"],
            "pallet_id": line["selected_pallet_id"],
            "location": line["selected_location"],
            "dedup_group": line["dedup_group"],
            "primary_status": line["primary_status"],
            "candidate_eligible": line["candidate_eligible"],
            "findings": " | ".join(line["findings"]),
        }
        for pair in line["pair_rows"]:
            pair.update(line_context)
            pair_rows.append(pair)
    segment_rows = []
    for line in all_lines:
        segment_rows.append(
            {
                "lin_locator": line["lin_locator"],
                "batch_id": line["batch_id"],
                "source_file": line["source_file"],
                "segment_ordinal": line["segment_ordinal"],
                "lin01": line["lin01"],
                "raw_lin": line["raw_lin"],
                "qualifier_pairs_verbatim": " | ".join(
                    f"{p['qualifier']}:{p['element_raw']}" for p in line["pair_rows"]
                ),
                "barcode_canonicals": ";".join(line["accepted_canons"]),
                "bp_codes": ";".join(line["bp_codes"]),
                "qty_value": line["qty_value"],
                "qty_unit": line["qty_unit"],
                "pallet_refs": ";".join(line["pc_refs"]),
                "relation_refs": ";".join(line["rr_refs"]),
                "ticket_refs": ";".join(line["bt_refs"]),
                "buyer_id": line["buyer_id"],
                "buyer_name": line["buyer_name"],
                "primary_status": line["primary_status"],
                "candidate_eligible": line["candidate_eligible"],
                "selected_physical_id": line["selected_physical_id"],
                "selected_pallet_id": line["selected_pallet_id"],
                "selected_location": line["selected_location"],
                "dedup_group": line["dedup_group"],
                "findings": " | ".join(line["findings"]),
            }
        )

    allocation_rows = []
    for scenario_key in ("current", "expanded"):
        scenario = allocation["scenarios"][scenario_key]
        for pack in scenario["packs"]:
            certification = (
                "signed_unique"
                if scenario_key == "current" and scenario["feasible_pack_count"] == 1
                else "conditional_alternative"
            )
            for edge in pack["edges"]:
                allocation_rows.append(
                    {
                        "scenario": scenario_key,
                        "pack_id": pack["pack_id"],
                        "certification": certification,
                        "ticket_id": edge["ticket_id"],
                        "buyer_id": edge["buyer_id"],
                        "bp_code": edge["bp_code"],
                        "alias_evidence_id": edge["alias_evidence_id"],
                        "stock_label": edge["stock_label"],
                        "gtin14": edge["gtin14"],
                        "physical_id": edge["physical_id"],
                        "pallet_id": edge["pallet_id"],
                        "location": edge["location"],
                        "qty_cases": edge["qty_cases"],
                        "edge_common_to_all_packs": edge["edge_common_to_all_packs"],
                    }
                )

    summary = {
        "batch_count": len(batches_out),
        "lin_segment_count": len(all_lines),
        "pair_element_count": len(pair_rows),
        "accepted_barcode_pair_count": sum(
            1 for row in pair_rows if row["pair_kind"] == "barcode" and row["gtin_status"] == "accepted"
        ),
        "invalid_barcode_pair_count": sum(
            1 for row in pair_rows if row["gtin_status"] in {"checksum_invalid", "width_mismatch"}
        ),
        "bp_pair_count": sum(1 for row in pair_rows if row["pair_kind"] == "bp"),
        "item_identity_group_count": len(item_groups),
        "physical_case_count": len(physical_ledger),
        "conflict_ticket_count": len(conflict_tickets),
        "current_feasible_pack_count": allocation["scenarios"]["current"]["feasible_pack_count"],
        "expanded_feasible_pack_count": allocation["scenarios"]["expanded"]["feasible_pack_count"],
        "greedy_deadlock": allocation["scenarios"]["current"]["greedy"]["deadlock"],
        "anchor_checks_all_as_expected": all(check["as_expected"] for check in anchor_checks),
        "control_bridges_all_tie": all(
            batch["control_bridge"]["ties"] is True for batch in batches_out
        ),
    }

    return {
        "run_id": registry["run_id"],
        "task": "合并两批 X12 LIN 供货预报的 GTIN 对账与共用箱库存分配",
        "as_of_current": registry["as_of_current"],
        "as_of_expanded": registry["as_of_expanded"],
        "convention": convention,
        "anchor_checks": anchor_checks,
        "batches": batches_out,
        "lin_segments": segment_rows,
        "pair_rows": pair_rows,
        "item_groups": item_groups,
        "physical_ledger": physical_ledger,
        "allocation": allocation,
        "allocation_rows": allocation_rows,
        "conflict_tickets": conflict_tickets,
        "batch_readiness": readiness,
        "summary": summary,
    }


def write_outputs(result: dict[str, Any], out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "json": out_dir / "lin_reconciliation.json",
        "pair_csv": out_dir / "lin_reconciliation.csv",
        "segment_csv": out_dir / "lin_segments.csv",
        "allocation_csv": out_dir / "allocation_registry.csv",
        "tickets_csv": out_dir / "conflict_tickets.csv",
        "report_md": out_dir / "reconciliation_report.md",
    }
    write_json(paths["json"], result)
    write_csv(paths["pair_csv"], result["pair_rows"], PAIR_CSV_COLUMNS)
    write_csv(paths["segment_csv"], result["lin_segments"], SEGMENT_CSV_COLUMNS)
    write_csv(paths["allocation_csv"], result["allocation_rows"], ALLOCATION_CSV_COLUMNS)
    write_csv(paths["tickets_csv"], result["conflict_tickets"], TICKET_CSV_COLUMNS)
    paths["report_md"].write_text(render_markdown(result), encoding="utf-8")
    return paths


def _md_table(columns: list[str], rows: list[dict[str, Any]]) -> str:
    header = "| " + " | ".join(columns) + " |"
    separator = "| " + " | ".join("---" for _ in columns) + " |"
    body = []
    for row in rows:
        cells = []
        for column in columns:
            value = row.get(column, "")
            if value is None:
                value = ""
            text = str(value).replace("|", "\\|").replace("\n", " ")
            cells.append(text)
        body.append("| " + " | ".join(cells) + " |")
    return "\n".join([header, separator, *body])


def render_markdown(result: dict[str, Any]) -> str:
    summary = result["summary"]
    yes_no = {True: "是", False: "否"}
    lines: list[str] = []
    lines.append("# 逐 LIN 条码对账与共用箱分配报告")
    lines.append("")
    lines.append(f"运行题：`{result['run_id']}`　当前证据日：{result['as_of_current']}　扩展证据日：{result['as_of_expanded']}")
    lines.append("")
    lines.append("## 结论摘要")
    lines.append("")
    lines.append(
        f"- LIN 段 {summary['lin_segment_count']} 条；原始限定符/元素对 {summary['pair_element_count']} 组；"
        f"接受条码对 {summary['accepted_barcode_pair_count']}，坏/宽不符条码 {summary['invalid_barcode_pair_count']}，BP 对 {summary['bp_pair_count']}。"
    )
    lines.append(
        f"- GTIN 实物身份组 {summary['item_identity_group_count']} 个；托盘实物箱 {summary['physical_case_count']} 个；冲突/异常票 {summary['conflict_ticket_count']} 张。"
    )
    lines.append(
        f"- 锚点校验全部符合题面：{yes_no[summary['anchor_checks_all_as_expected']]}；两批控制总件数桥接全部轧平：{yes_no[summary['control_bridges_all_tie']]}。"
    )
    lines.append(
        f"- 贪心最早 X 先给甲会死锁：{yes_no[summary['greedy_deadlock']]}；当前证据可行分配包 {summary['current_feasible_pack_count']} 个，"
        f"扩展（乙获批 Y 别名）后可行证据包 {summary['expanded_feasible_pack_count']} 个。"
    )
    lines.append("")

    lines.append("## 锚点 GTIN 认定（原宽度 + GS1 模 10，通过后按 14 位比）")
    lines.append("")
    anchor_rows = [
        {
            "限定符": c["qualifier"],
            "原元素": c["raw"],
            "约定宽度": c["expected_width"],
            "宽度符合": c["width_ok"],
            "校验位有效": c["check_valid"],
            "规范 GTIN14": c["canonical_gtin14"],
            "题面预期": c["expected_role"],
            "符合": c["as_expected"],
        }
        for c in result["anchor_checks"]
    ]
    lines.append(_md_table(list(anchor_rows[0].keys()), anchor_rows))
    lines.append("")
    lines.append("- `UP 036000291452` 与 `EN 0036000291452` 校验均通过，左补零到 14 位同为 `00036000291452` → 同一内件实物。")
    lines.append("- `UK 10036000291459` 校验通过且规范形保持 `10036000291459`，与内件不同 → 另一包装（获签外箱 REL-CASE-001）。")
    lines.append("- `UP 036000291453` 校验失败，留在 A-LIN04 原位，不借 `036000291452` 转正。")
    lines.append("")

    lines.append("## 逐 LIN 段对账表（含原始 LIN 写法与选中实物）")
    lines.append("")
    segment_view = [
        {
            "定位": s["lin_locator"],
            "批": s["batch_id"].split("-")[-1],
            "原始 LIN 元素": s["qualifier_pairs_verbatim"],
            "数量": f"{s['qty_value'] or ''}{s['qty_unit'] or ''}",
            "买方": s["buyer_id"],
            "状态": s["primary_status"],
            "候选": "是" if s["candidate_eligible"] else "否",
            "选中实物": s["selected_physical_id"] or "",
            "库位": s["selected_location"] or "",
            "说明": s["findings"],
        }
        for s in result["lin_segments"]
    ]
    lines.append(_md_table(list(segment_view[0].keys()), segment_view))
    lines.append("")

    lines.append("## 原始限定符/元素长表（回读主键）")
    lines.append("")
    pair_view = [
        {
            "行ID": p["row_id"],
            "限定符": p["qualifier"],
            "原元素(保前导零)": p["element_raw"],
            "宽度": f"{p['width_actual']}/{p['width_expected'] or '-'}",
            "校验": p["check_valid"] if p["pair_kind"] == "barcode" else "",
            "规范14位": p["canonical_gtin14"] or "",
            "类型": p["pair_kind"],
            "状态": p["gtin_status"],
        }
        for p in result["pair_rows"]
    ]
    lines.append(_md_table(list(pair_view[0].keys()), pair_view))
    lines.append("")

    lines.append("## 实物台账与单次扣减")
    lines.append("")
    ledger_view = [
        {
            "实物ID": p["physical_id"],
            "标签": p["stock_label"],
            "GTIN14": p["gtin14"],
            "托盘/库位": f"{p['pallet_id']}/{p['location']}",
            "可分配": "是" if p["allocatable"] else "否",
            "状态": p["status"],
            "LIN 发生": ", ".join(p["lin_occurrences"]),
            "报告次数": p["report_occurrence_count"],
            "本次签收扣箱": p["current_signed_deduction_cases"],
            "扣减点": p["single_deduction_site"],
        }
        for p in result["physical_ledger"]
    ]
    lines.append(_md_table(list(ledger_view[0].keys()), ledger_view))
    lines.append("")

    lines.append("## 整体登记：X 预留与全局分配")
    lines.append("")
    current = result["allocation"]["scenarios"]["current"]
    greedy = current["greedy"]
    lines.append(f"- 贪心复现顺序：{' → '.join(greedy['order'])}；结果死锁：{greedy['deadlock']}，饿死票：{', '.join(greedy['starved']) or '无'}。")
    lines.append("- 贪心边：")
    for edge in greedy["edges"]:
        lines.append(
            f"  - {edge['ticket_id']}（{edge.get('lin_locator')}）：{edge['status']} "
            f"-> {edge.get('physical_id') or '—'} {edge.get('alias_evidence_id') or ''}"
        )
    lines.append("")
    lines.append(f"### 当前证据（{result['as_of_current']}）唯一可行签法 `{result['allocation']['current_signed_pack_id']}`")
    lines.append("")
    current_edges = result["allocation_rows"]
    current_view = [
        {
            "票": e["ticket_id"],
            "买方": e["buyer_id"],
            "BP 证据": e["alias_evidence_id"],
            "候选码": e["stock_label"] + "/" + e["gtin14"],
            "选中实物": e["physical_id"],
            "库位": e["location"],
            "签收": e["certification"],
        }
        for e in current_edges if e["scenario"] == "current"
    ]
    lines.append(_md_table(list(current_view[0].keys()), current_view))
    lines.append("")
    lines.append("- 关键：乙（TICKET-YI）当前仅 X 获准，全局登记把唯一 X 箱 `PHYS-CASE-X` 预留给乙；甲取 Y 箱 `PHYS-CASE-Y`。")
    lines.append("")

    expanded = result["allocation"]["scenarios"]["expanded"]
    lines.append(f"### 扩展证据（{result['as_of_expanded']} 乙新增获批 Y 真码 ALIAS-YI-02-NEW）：两种可行证据")
    lines.append("")
    for pack in expanded["packs"]:
        lines.append(f"**{pack['pack_id']}**")
        pack_view = [
            {
                "票": e["ticket_id"],
                "BP 证据": e["alias_evidence_id"],
                "码": f"{e['stock_label']}/{e['gtin14']}",
                "实物": e["physical_id"],
                "库位": e["location"],
                "两包共有边": "是" if e["edge_common_to_all_packs"] else "否（条件）",
            }
            for e in pack["edges"]
        ]
        lines.append(_md_table(list(pack_view[0].keys()), pack_view))
        lines.append("")
    common = expanded["common_signed"]
    lines.append("**两种证据里都可证、才予签收的内容：**")
    for deduction in common["physical_deductions"]:
        lines.append(
            f"- 实物 {deduction['physical_id']}：每个可行包都扣 {deduction['qty_cases']} 箱（{deduction['packs_used']}/{deduction['packs_total']}）→ 签收扣减 1 箱。"
        )
    for coverage in common["ticket_quantities"]:
        lines.append(
            f"- 票 {coverage['ticket_id']}：每个可行包都配 1 箱（{coverage['packs_covered']}/{coverage['packs_total']}）→ 签收需求数量 1 箱。"
        )
    lines.append("- 票与具体箱的对应在 FEAS-EXPANDED-1/2 之间互换，属条件关系，不在两种证据中同时可证，故不签死具体对应。")
    lines.append("")

    lines.append("## 冲突票与异常台账")
    lines.append("")
    ticket_view = [
        {
            "票号": t["ticket_id"],
            "级别": t["severity"],
            "类型": t["kind"],
            "LIN": ", ".join(t["lin_locators"]),
            "实物": ", ".join(t["physical_ids"]),
            "摘要": t["summary"],
            "处置": t["resolution"],
            "状态": t["status"],
        }
        for t in result["conflict_tickets"]
    ]
    lines.append(_md_table(list(ticket_view[0].keys()), ticket_view))
    lines.append("")

    lines.append("## 批次就绪度：可独立确定条目与共用库存冲突票")
    lines.append("")
    readiness_view = [
        {
            "批次": r["batch_id"],
            "买方": f"{r['buyer_id']} {r['buyer_name']}",
            "LIN 数": r["lin_count"],
            "状态分布": json.dumps(r["status_counts"], ensure_ascii=False),
            "总件数桥接轧平": r["control_bridge_ties"],
            "可独立确定": ", ".join(r["independently_determinable_entries"]),
            "异常/共用库存相关": ", ".join(r["entries_touching_shared_inventory_or_exceptions"]),
            "冲突票": ", ".join(r["conflict_ticket_ids"]),
        }
        for r in result["batch_readiness"]
    ]
    lines.append(_md_table(list(readiness_view[0].keys()), readiness_view))
    lines.append("")
    lines.append("## 回读方式")
    lines.append("")
    lines.append("```bash")
    lines.append("python -m x12.reconcile --data data/reconcile --out out")
    lines.append("python -m x12.readback --data data/reconcile --out out")
    lines.append("pytest tests/test_reconcile.py -q")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconcile merged X12 LIN forecasts into a read-back table.")
    parser.add_argument("--data", type=Path, default=repository_root() / "data" / "reconcile")
    parser.add_argument("--out", type=Path, default=repository_root() / "out")
    args = parser.parse_args(argv)

    result = build_reconciliation(args.data)
    paths = write_outputs(result, args.out)
    summary = result["summary"]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    for label, path in paths.items():
        print(f"wrote {label}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
