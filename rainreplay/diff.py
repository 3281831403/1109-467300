"""Compare two sealed issuances and explain what the correction changed.

The comparison is business-field based (not signing ids, which are issuance
scoped). Sources absent from the correction set must reproduce their previous
signing and handover records exactly — the "C 按旧回条交" guarantee.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .ledger import LoadedRun
from .model import Correction, clean_volume, natural_sort_key

VOL_TOL = 1e-7


def _allocations(run: LoadedRun, source_id: str) -> List[Dict[str, Any]]:
    rows = [
        signing for signing in run.snapshot.get("signings", [])
        if signing["source_id"] == source_id
    ]
    agg: Dict[Tuple[str, int], float] = {}
    for row in rows:
        key = (row["port_id"], int(row["minute"]))
        agg[key] = agg.get(key, 0.0) + float(row["amount"])
    return [
        {"port_id": port, "minute": minute, "amount": clean_volume(amount)}
        for (port, minute), amount in sorted(agg.items(), key=lambda kv: (kv[0][1], kv[0][0]))
    ]


def _allocation_key(allocations: List[Dict[str, Any]]) -> List[Tuple[str, int, float]]:
    return sorted(
        (item["port_id"], int(item["minute"]), round(float(item["amount"]), 6))
        for item in allocations
    )


def _handover_business_rows(run: LoadedRun) -> List[Dict[str, Any]]:
    rows = []
    for handover in run.snapshot.get("handovers", []):
        rows.append({
            "edge_id": handover["edge_id"],
            "source_id": handover["source_id"],
            "depart_minute": int(handover["depart_minute"]),
            "arrive_minute": int(handover["arrive_minute"]),
            "travel_minutes": int(handover["travel_minutes"]),
            "proportion": float(handover["proportion"]),
            "volume": round(float(handover["volume"]), 9),
        })
    return rows


@dataclass
class DiffResult:
    previous_issuance: str
    new_issuance: str
    corrections: List[Dict[str, Any]]
    destination_changes: List[Dict[str, Any]] = field(default_factory=list)
    edge_handover_deltas: List[Dict[str, Any]] = field(default_factory=list)
    carry_forward: List[Dict[str, Any]] = field(default_factory=list)
    blast_radius_sources: List[str] = field(default_factory=list)
    unaffected_sources: List[str] = field(default_factory=list)
    receipt_carry_guarantee: bool = True
    conservation_ok: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "previous_issuance": self.previous_issuance,
            "new_issuance": self.new_issuance,
            "corrections": self.corrections,
            "destination_changes": self.destination_changes,
            "edge_handover_deltas": self.edge_handover_deltas,
            "carry_forward": self.carry_forward,
            "blast_radius_sources": self.blast_radius_sources,
            "unaffected_sources": self.unaffected_sources,
            "receipt_carry_guarantee": self.receipt_carry_guarantee,
            "conservation_ok": self.conservation_ok,
        }


def compute_blast_radius(previous: LoadedRun, corrected_source_ids: set[str]) -> set[str]:
    """Closure of sources that share a capped port-minute duty batch with a
    corrected source in the previous receipt ledger.

    A correction changes the volume of one source; at any monitoring port the
    per-minute cap is shared by every source arriving in that minute in duty
    order, so every source in the same ``port_batch`` can be reallocated.
    Repeating the closure through downstream batches follows the remainder
    along original edges. Sources outside this closure never touched the
    affected branch and must be delivered verbatim from the old receipts
    (the C rule).
    """
    batches: Dict[tuple[str, int], set[str]] = {}
    for event in previous.events:
        if event.get("type") != "port_batch":
            continue
        key = (event["port_id"], int(event["minute"]))
        sources = {item["source_id"] for item in event.get("arriving", []) if item.get("source_id")}
        batches.setdefault(key, set()).update(sources)

    affected = set(corrected_source_ids)
    expanding = True
    while expanding:
        expanding = False
        for batch_sources in batches.values():
            shared = batch_sources & affected
            if shared:
                newcomers = batch_sources - affected
                if newcomers:
                    affected.update(newcomers)
                    expanding = True
    return affected


def compare_runs(previous: LoadedRun,
                 new: LoadedRun,
                 corrections: Optional[List[Correction]] = None) -> DiffResult:
    corrections = corrections or []
    corrected_ids = {correction.source_id for correction in corrections}
    correction_by_source = {item.source_id: item for item in corrections}

    all_sources = sorted(
        set(previous.snapshot.get("source_amounts", {})) | set(new.snapshot.get("source_amounts", {})),
        key=natural_sort_key,
    )

    destination_changes: List[Dict[str, Any]] = []
    for source_id in all_sources:
        old_amount = float(previous.snapshot.get("source_amounts", {}).get(source_id, 0.0))
        new_amount = float(new.snapshot.get("source_amounts", {}).get(source_id, 0.0))
        old_alloc = _allocations(previous, source_id)
        new_alloc = _allocations(new, source_id)
        old_key = _allocation_key(old_alloc)
        new_key = _allocation_key(new_alloc)
        is_corrected = source_id in corrected_ids

        if abs(old_amount - new_amount) <= VOL_TOL and old_key == new_key:
            status = "unchanged"
            detail = "签发口与分钟与上一版回条完全一致"
        elif new_amount <= VOL_TOL and old_amount > VOL_TOL:
            status = "removed"
            detail = f"更正后新量为 {clean_volume(new_amount)}，该源不再入雨，原签发记录在 {previous.issuance} 回条中封存"
        elif old_amount <= VOL_TOL and new_amount > VOL_TOL:
            status = "added"
            detail = f"更正后新量为 {clean_volume(new_amount)}，新增签发"
        elif old_key != new_key:
            status = "changed"
            detail = "真实首收口/分钟或分配量发生变化"
        else:
            status = "amount_only"
            detail = "签发去向不变，仅雨量总量变化"

        propagated = (not is_corrected) and status in {"changed", "removed", "added", "amount_only"}
        if propagated:
            detail += "；该源不在更正页中，变化由容量/值班顺序重分配沿原边传导"
        if is_corrected:
            correction = correction_by_source.get(source_id)
            if correction is not None:
                detail += (
                    f"；更正页 {correction.correction_id}：旧量 {clean_volume(correction.old_amount)}"
                    f" → 新量 {clean_volume(correction.new_amount)}"
                )

        destination_changes.append({
            "source_id": source_id,
            "old_amount": clean_volume(old_amount),
            "new_amount": clean_volume(new_amount),
            "status": status,
            "corrected": is_corrected,
            "propagated": propagated,
            "old_allocation": old_alloc,
            "new_allocation": new_alloc,
            "detail": detail,
        })

    old_handovers = _handover_business_rows(previous)
    new_handovers = _handover_business_rows(new)

    def handover_map(rows: List[Dict[str, Any]]) -> Dict[Tuple[str, str, int], Dict[str, Any]]:
        mapped: Dict[Tuple[str, str, int], Dict[str, Any]] = {}
        for row in rows:
            key = (row["edge_id"], row["source_id"], row["depart_minute"])
            if key in mapped:
                mapped[key]["volume"] = round(mapped[key]["volume"] + row["volume"], 9)
            else:
                mapped[key] = dict(row)
        return mapped

    old_map = handover_map(old_handovers)
    new_map = handover_map(new_handovers)
    edge_deltas: List[Dict[str, Any]] = []
    for key in sorted(set(old_map) | set(new_map), key=lambda item: (item[0], natural_sort_key(item[1]), item[2])):
        old_row = old_map.get(key)
        new_row = new_map.get(key)
        v1_volume = clean_volume(old_row["volume"] if old_row else 0.0)
        v2_volume = clean_volume(new_row["volume"] if new_row else 0.0)
        delta = clean_volume(v2_volume - v1_volume)
        reference = new_row or old_row
        edge_deltas.append({
            "edge_id": key[0],
            "source_id": key[1],
            "depart_minute": key[2],
            "travel_minutes": reference["travel_minutes"],
            "proportion": reference["proportion"],
            "arrive_minute": key[2] + reference["travel_minutes"],
            "v1_volume": v1_volume,
            "v2_volume": v2_volume,
            "delta": delta,
            "changed": abs(delta) > 1e-6,
        })

    blast_radius = compute_blast_radius(previous, corrected_ids)
    carry_forward: List[Dict[str, Any]] = []
    for source_id in all_sources:
        old_sign_refs = sorted(
            f"{row['port_id']}@{row['minute']}:{round(float(row['amount']), 6)}"
            for row in _allocations(previous, source_id)
        )
        new_sign_refs = sorted(
            f"{row['port_id']}@{row['minute']}:{round(float(row['amount']), 6)}"
            for row in _allocations(new, source_id)
        )
        old_edges = sorted(
            f"{row['edge_id']}@{row['depart_minute']}+{row['travel_minutes']}:{row['volume']}"
            for row in old_handovers if row["source_id"] == source_id
        )
        new_edges = sorted(
            f"{row['edge_id']}@{row['depart_minute']}+{row['travel_minutes']}:{row['volume']}"
            for row in new_handovers if row["source_id"] == source_id
        )
        identical = old_sign_refs == new_sign_refs and old_edges == new_edges
        in_blast = source_id in blast_radius
        if identical:
            detail = "签发与原边交接与上一版回条逐字段一致，按旧回条交"
        elif in_blast:
            detail = "位于更正影响闭包内（与更正源共享过某口某分钟限量批次或其下游），变化为预期传导"
        else:
            detail = "不在更正影响分支内却出现差异，需人工核查（违反旧回条交付约定）"
        carry_forward.append({
            "source_id": source_id,
            "identical": identical,
            "in_blast_radius": in_blast,
            "v1_signing_refs": old_sign_refs,
            "v2_signing_refs": new_sign_refs,
            "detail": detail,
        })

    unaffected = [source_id for source_id in all_sources if source_id not in blast_radius]
    guarantee = all(
        row["identical"] for row in carry_forward if not row["in_blast_radius"]
    )

    conservation_ok = (
        previous.snapshot.get("conservation", {}).get("unaccounted", 0) == 0
        and new.snapshot.get("conservation", {}).get("unaccounted", 0) == 0
    )

    return DiffResult(
        previous_issuance=previous.issuance,
        new_issuance=new.issuance,
        corrections=[correction.to_dict() for correction in corrections],
        destination_changes=destination_changes,
        edge_handover_deltas=edge_deltas,
        carry_forward=carry_forward,
        blast_radius_sources=sorted(blast_radius, key=natural_sort_key),
        unaffected_sources=unaffected,
        receipt_carry_guarantee=guarantee,
        conservation_ok=conservation_ok,
    )


def write_diff_artifacts(diff: DiffResult, out_dir: str | Path) -> Dict[str, Path]:
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)

    destination_path = directory / "destination_changes.csv"
    with open(destination_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "source_id", "old_amount", "new_amount", "status", "corrected", "propagated",
            "old_allocation", "new_allocation", "detail",
        ])
        writer.writeheader()
        for row in diff.destination_changes:
            writer.writerow({
                **row,
                "old_allocation": json.dumps(row["old_allocation"], ensure_ascii=False),
                "new_allocation": json.dumps(row["new_allocation"], ensure_ascii=False),
            })

    edge_path = directory / "edge_handover_diff.csv"
    with open(edge_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "edge_id", "source_id", "depart_minute", "travel_minutes", "arrive_minute",
            "proportion", "v1_volume", "v2_volume", "delta", "changed",
        ])
        writer.writeheader()
        for row in diff.edge_handover_deltas:
            writer.writerow(row)

    carry_path = directory / "carry_forward.csv"
    with open(carry_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "source_id", "identical", "in_blast_radius",
            "v1_signing_refs", "v2_signing_refs", "detail",
        ])
        writer.writeheader()
        for row in diff.carry_forward:
            writer.writerow({
                **row,
                "v1_signing_refs": json.dumps(row["v1_signing_refs"], ensure_ascii=False),
                "v2_signing_refs": json.dumps(row["v2_signing_refs"], ensure_ascii=False),
            })

    json_path = directory / "diff_vs_previous.json"
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(diff.to_dict(), handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")

    return {
        "destination_changes_csv": destination_path,
        "edge_handover_diff_csv": edge_path,
        "carry_forward_csv": carry_path,
        "diff_json": json_path,
    }
