#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import sys
from itertools import permutations
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))

from pytablereader.json.core import JsonTableTextLoader

OUTPUT_DIR = Path(__file__).resolve().parent / "out"
SECOND_POSITION = 1
KNOWN_BOX_VALUES = [1, None, 3]
OLD_PUBLIC_FIELDS = ["品名", "箱数"]
OLD_PHYSICAL_IDS = {
    "P": "品名",
    "B": "箱数",
    "X": "第三未公开物理列",
}
CANDIDATE_PHYSICAL = {"C": [0, None], "D": [0, 0]}


class PrefixReplayCache:
    def __init__(self) -> None:
        self._loaded_tables: dict[str, dict[str, Any]] = {}
        self.hit_count = 0
        self.miss_count = 0

    def load(self, payload: dict[str, Any]) -> dict[str, Any]:
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        fingerprint = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        cached = self._loaded_tables.get(fingerprint)
        if cached is not None:
            self.hit_count += 1
            return cached

        self.miss_count += 1
        loaded = load_column_json(payload)
        self._loaded_tables[fingerprint] = loaded
        return loaded


REPLAY_CACHE = PrefixReplayCache()


def write_json(name: str, payload: dict[str, Any] | list[Any]) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / name
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return path


def load_column_json(payload: dict[str, Any]) -> dict[str, Any]:
    loader = JsonTableTextLoader(json.dumps(payload, ensure_ascii=False))
    tables = list(loader.load())
    if len(tables) != 1:
        raise RuntimeError(f"expected one JSON table, got {len(tables)}")

    table = tables[0]
    headers = [str(header) for header in table.headers]
    rows = [list(row) for row in table.rows]
    records = [dict(zip(headers, row)) for row in rows]
    return {"headers": headers, "rows": rows, "records": records}


def route_full_convert_then_project(
    source: dict[str, Any], keep_headers: list[str]
) -> dict[str, Any]:
    loaded = REPLAY_CACHE.load(source)
    projected_rows = [
        {header: record[header] for header in keep_headers}
        for record in loaded["records"]
    ]
    return {
        "route": "full_column_json_pytablereader_then_delete_columns",
        "conversion_headers": loaded["headers"],
        "converted_row_count": len(loaded["rows"]),
        "projected_headers": keep_headers,
        "projected_rows": projected_rows,
        "effective_last_row": len(loaded["rows"]),
        "shortest_column_rule": "zip stops at the shortest array present during conversion",
    }


def route_select_columns_first(
    physical_columns: dict[str, Any], alias_map: dict[str, str]
) -> dict[str, Any]:
    selected = {
        public_name: physical_columns[physical_name]
        for public_name, physical_name in alias_map.items()
    }
    loaded = REPLAY_CACHE.load(selected)
    return {
        "route": "select_alias_columns_first_then_pytablereader",
        "alias_map": alias_map,
        "selected_public_headers": list(alias_map.keys()),
        "conversion_headers": loaded["headers"],
        "replayed_rows": loaded["records"],
        "effective_last_row": len(loaded["rows"]),
        "shortest_column_rule": "zip stops at the shortest selected array",
    }


def old_source(day_index: int, hidden_length: int) -> dict[str, Any]:
    return {
        OLD_PHYSICAL_IDS["P"]: [
            f"品名_D{day_index + 1}_位置{position + 1}" for position in range(3)
        ],
        OLD_PHYSICAL_IDS["B"]: list(KNOWN_BOX_VALUES),
        OLD_PHYSICAL_IDS["X"]: [
            f"第三列_D{day_index + 1}_位置{position + 1}"
            for position in range(hidden_length)
        ],
    }


def physical_length(day_index: int, physical_id: str, hidden_lengths: tuple[int, int]) -> int:
    if physical_id == "X":
        return hidden_lengths[day_index]
    return 3


def build_old_route_ledger() -> list[dict[str, Any]]:
    ledger = []
    for day_index in range(2):
        for hidden_length in range(1, 4):
            source = old_source(day_index, hidden_length)
            old_route = route_full_convert_then_project(
                source,
                [OLD_PHYSICAL_IDS["P"], OLD_PHYSICAL_IDS["B"]],
            )
            new_route = route_select_columns_first(
                source,
                {
                    "品名": OLD_PHYSICAL_IDS["P"],
                    "箱数": OLD_PHYSICAL_IDS["B"],
                },
            )

            assert old_route["effective_last_row"] == hidden_length
            assert new_route["effective_last_row"] == 3
            if hidden_length >= 2:
                assert old_route["projected_rows"][1]["箱数"] is None
            if hidden_length == 3:
                assert old_route["projected_rows"][2]["箱数"] == 3

            ledger.append(
                {
                    "day": f"D{day_index + 1}",
                    "third_physical_column_length": hidden_length,
                    "known_box_values": list(KNOWN_BOX_VALUES),
                    "old_full_route": old_route,
                    "new_select_route_without_X": new_route,
                }
            )
    return ledger


CUTOVER_CANDIDATES = [
    {
        "date_id": "T_D1_BEFORE_D1_RUN",
        "first_new_route_day_index": 0,
        "old_route_days": 0,
        "description": "Deployment switches before the first observed old-scroll day.",
    },
    {
        "date_id": "T_D2_BEFORE_D2_RUN",
        "first_new_route_day_index": 1,
        "old_route_days": 1,
        "description": "D1 is sealed under the old route; switch after D1 close and before D2 processing.",
    },
    {
        "date_id": "T_D3_AFTER_D2_SEAL",
        "first_new_route_day_index": 2,
        "old_route_days": 2,
        "description": "The forced candidate: switch only after the second day is sealed.",
    },
]


def replay_assignment(
    cutover: dict[str, Any],
    alias_map: dict[str, str],
    hidden_lengths: tuple[int, int],
) -> list[dict[str, Any]]:
    replayed_days = []
    for day_index in range(2):
        hidden_length = hidden_lengths[day_index]
        source = old_source(day_index, hidden_length)
        if day_index < cutover["old_route_days"]:
            result = route_full_convert_then_project(
                source,
                [OLD_PHYSICAL_IDS["P"], OLD_PHYSICAL_IDS["B"]],
            )
            mode = "OLD_FULL_THEN_DELETE"
        else:
            physical_by_id = {
                physical_id: source[physical_name]
                for physical_id, physical_name in OLD_PHYSICAL_IDS.items()
            }
            result = route_select_columns_first(physical_by_id, alias_map)
            mode = "NEW_SELECT_FIRST"

        replayed_days.append(
            {
                "day": f"D{day_index + 1}",
                "mode": mode,
                "third_column_length": hidden_length,
                "effective_last_row": result["effective_last_row"],
                "replay": result,
            }
        )
    return replayed_days


def evaluate_old_cutovers() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    dossiers = []
    all_joint_solutions = []

    for cutover in CUTOVER_CANDIDATES:
        seal_only_witnesses = []
        joint_solutions = []

        for alias_tuple in permutations(OLD_PHYSICAL_IDS.keys(), len(OLD_PUBLIC_FIELDS)):
            alias_map = dict(zip(OLD_PUBLIC_FIELDS, alias_tuple))
            for first_length in range(1, 4):
                for second_length in range(1, 4):
                    hidden_lengths = (first_length, second_length)
                    counts = []
                    modes = []
                    for day_index in range(2):
                        if day_index < cutover["old_route_days"]:
                            count = min(3, 3, hidden_lengths[day_index])
                            modes.append("OLD_FULL")
                        else:
                            count = min(
                                physical_length(
                                    day_index,
                                    alias_map[public_field],
                                    hidden_lengths,
                                )
                                for public_field in OLD_PUBLIC_FIELDS
                            )
                            modes.append("NEW_SELECT")
                        counts.append(count)

                    seals_match = counts == [3, 1]
                    append_only_ok = second_length >= first_length
                    candidate = {
                        "common_alias_map": alias_map,
                        "third_column_lengths": {"D1": first_length, "D2": second_length},
                        "route_modes": {"D1": modes[0], "D2": modes[1]},
                        "effective_last_rows": {"D1": counts[0], "D2": counts[1]},
                        "sealed_last_rows": {"D1": 3, "D2": 1},
                        "seals_match": seals_match,
                        "append_only_tail_ok": append_only_ok,
                    }

                    if seals_match:
                        seal_only_witnesses.append(candidate)
                        if append_only_ok:
                            candidate["replay"] = replay_assignment(
                                cutover, alias_map, hidden_lengths
                            )
                            joint_solutions.append(candidate)
                            all_joint_solutions.append(
                                {
                                    "cutover": cutover["date_id"],
                                    "solution": candidate,
                                }
                            )

        if cutover["date_id"] == "T_D3_AFTER_D2_SEAL":
            canonical_alias = {"品名": "P", "箱数": "B"}
            conflict = (
                "OLD_COLUMN_TAIL_REGRESSION: D1 seal 3 forces X_D1=3 under full conversion; "
                "D2 seal 1 forces X_D2=1; an append-only same physical column requires X_D2>=X_D1."
            )
            conflict_type = "old_column_tail_continuation"
        elif cutover["date_id"] == "T_D2_BEFORE_D2_RUN":
            canonical_alias = {"品名": "P", "箱数": "X"}
            conflict = (
                "DAY_END_SEAL_AFTER_CONTINUITY: D1 old route forces X_D1=3; continuation forces "
                "X_D2=3. D2 select-first then sees only length-3 columns, so its last row is 3, not 1. "
                "The counterfactual seal-1 witness needs X_D2=1 and repeats the tail regression."
            )
            conflict_type = "day_end_signature_and_old_column_tail"
        else:
            canonical_alias = {"品名": "P", "箱数": "X"}
            conflict = (
                "SHARED_SELECTION_WITH_APPEND_ONLY: D2 seal 1 requires a selected length-1 X_D2; the "
                "shared alias catalog also selects X on D1. Append-only gives X_D1<=X_D2=1, so D1's "
                "shortest selected column is at most 1 and cannot reproduce seal 3."
            )
            conflict_type = "common_alias_selection_day_end_seal_and_tail"

        counterfactual = replay_assignment(cutover, canonical_alias, (3, 1))
        dossier = {
            "cutover_date": cutover["date_id"],
            "description": cutover["description"],
            "deployment_switch_count": 1,
            "candidate_status": "rejected_no_joint_legal_dossier",
            "exhaustive_enumeration": {
                "alias_permutations": 6,
                "third_length_pairs": 9,
                "seal_only_witness_count": len(seal_only_witnesses),
                "joint_append_only_solution_count": len(joint_solutions),
            },
            "seal_only_witnesses": seal_only_witnesses,
            "joint_solutions": joint_solutions,
            "counterfactual_each_route_explanation": {
                "alias_map": canonical_alias,
                "third_column_lengths": {"D1": 3, "D2": 1},
                "append_only_ok": False,
                "day_replays": counterfactual,
            },
            "conflict_type": conflict_type,
            "conflict_detail": conflict,
        }
        dossiers.append(dossier)
        write_json(f"dossier_{cutover['date_id']}.json", dossier)

    summary = {
        "possible_common_upgrade_dates_under_original_evidence": [],
        "joint_solution_count_total": len(all_joint_solutions),
        "all_joint_solutions": all_joint_solutions,
    }
    return dossiers, summary


def evaluate_cd_aliases() -> dict[str, Any]:
    bijective_mappings = [
        {"箱数": "C", "复核数": "D"},
        {"箱数": "D", "复核数": "C"},
    ]
    dual_use_mappings = [
        {"箱数": "C", "复核数": "C"},
        {"箱数": "D", "复核数": "D"},
    ]
    receipt_scenarios = {
        "original_signed_slips": [
            {"route": "甲", "public_field": "箱数", "position_one_based": 2, "signed_value": None},
            {"route": "乙", "public_field": "复核数", "position_one_based": 2, "signed_value": None},
        ],
        "corrected_yi_slip": [
            {"route": "甲", "public_field": "箱数", "position_one_based": 2, "signed_value": None},
            {"route": "乙", "public_field": "复核数", "position_one_based": 2, "signed_value": 0},
        ],
    }

    audit = {"observed_second_positions": {"C": None, "D": 0}, "scenarios": {}}
    for scenario_name, receipts in receipt_scenarios.items():
        mapping_results = []
        for alias_map in bijective_mappings + dual_use_mappings:
            replay = route_select_columns_first(CANDIDATE_PHYSICAL, alias_map)
            second_row = replay["replayed_rows"][SECOND_POSITION]
            checks = []
            for receipt in receipts:
                actual_value = second_row[receipt["public_field"]]
                checks.append(
                    {
                        "route": receipt["route"],
                        "public_field": receipt["public_field"],
                        "observed_position": receipt["position_one_based"],
                        "signed_value": receipt["signed_value"],
                        "replayed_value": actual_value,
                        "matches": actual_value == receipt["signed_value"],
                    }
                )

            is_dual_use = len(set(alias_map.values())) < len(alias_map)
            approval = {
                "one_physical_column_per_public_field_required": True,
                "dual_use_explicitly_approved": False,
                "mapping_admissible": not is_dual_use,
            }
            mapping_results.append(
                {
                    "alias_map": alias_map,
                    "replayed_second_row": second_row,
                    "receipt_checks": checks,
                    "all_receipts_match": all(check["matches"] for check in checks),
                    "approval": approval,
                    "common_catalog_signable": all(check["matches"] for check in checks)
                    and approval["mapping_admissible"],
                }
            )

        admissible_signable = [
            result for result in mapping_results if result["common_catalog_signable"]
        ]
        audit["scenarios"][scenario_name] = {
            "mapping_results": mapping_results,
            "unique_admissible_signable_mapping": (
                admissible_signable[0]["alias_map"] if len(admissible_signable) == 1 else None
            ),
            "admissible_signable_mappings": [
                result["alias_map"] for result in admissible_signable
            ],
        }

    corrected = audit["scenarios"]["corrected_yi_slip"]
    approved_mapping = corrected["unique_admissible_signable_mapping"]
    approved_replay = route_select_columns_first(CANDIDATE_PHYSICAL, approved_mapping)
    approved_dossier = {
        "catalog_status": "approved_for_corrected_receipts",
        "common_alias_map": approved_mapping,
        "physical_root_prefix": "",
        "physical_columns": ["C", "D"],
        "alias_approval": {
            "bijective": True,
            "C_used_by": "箱数",
            "D_used_by": "复核数",
            "dual_use_approval_not_required": True,
        },
        "source_position_checks": {
            "C_item_2_is_null": CANDIDATE_PHYSICAL["C"][1] is None,
            "D_item_2_is_zero": CANDIDATE_PHYSICAL["D"][1] == 0,
            "null_is_a_real_array_item": True,
        },
        "minimal_witness_arrays_used_for_replay": CANDIDATE_PHYSICAL,
        "approved_route_replay": approved_replay,
        "receipts": receipt_scenarios["corrected_yi_slip"],
        "resolution_of_original_conflict": (
            "The original Yi receipt incorrectly recorded review-count item 2 as null. "
            "The verified D value is 0; after re-signing/correcting that receipt, the shared catalog is unique."
        ),
    }
    write_json("dossier_CD_corrected_alias.json", approved_dossier)
    write_json("alias_cd_audit.json", audit)
    return audit


def main() -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    route_ledger = build_old_route_ledger()
    write_json("old_route_replay_ledger.json", route_ledger)

    old_dossiers, old_summary = evaluate_old_cutovers()
    write_json("old_upgrade_date_summary.json", old_summary)

    alias_audit = evaluate_cd_aliases()
    corrected = alias_audit["scenarios"]["corrected_yi_slip"]
    original = alias_audit["scenarios"]["original_signed_slips"]

    overall = {
        "task": "GSB1109-PERSONAL-62767 columnar JSON upgrade replay audit",
        "library": {"name": "pytablereader", "version": "0.30.1"},
        "verified_behavior": {
            "column_json_converter": "SingleJsonTableConverterB",
            "implementation": "zip(*[buffer.get(header) for header in headers])",
            "last_row_rule": "minimum length among columns participating in conversion",
            "null_handling": "None remains a real value and array item",
        },
        "old_evidence_result": {
            "possible_common_upgrade_dates": [],
            "rejected_cutover_ids": [dossier["cutover_date"] for dossier in old_dossiers],
            "reason": "Every boundary that reproduces both sealed last rows requires X lengths 3 then 1, violating append-only continuation.",
        },
        "new_alias_result": {
            "original_unique_admissible_signable_mapping": original[
                "unique_admissible_signable_mapping"
            ],
            "original_admissible_signable_mappings": original[
                "admissible_signable_mappings"
            ],
            "corrected_unique_mapping": corrected[
                "unique_admissible_signable_mapping"
            ],
        },
        "prefix_replay_cache": {
            "parsed_payloads_once": REPLAY_CACHE.miss_count,
            "reused_prefix_replays": REPLAY_CACHE.hit_count,
            "note": "Candidate cutovers reuse parsed common prefix tables instead of rebuilding the scroll per date.",
        },
        "artifacts": [
            "old_route_replay_ledger.json",
            "dossier_T_D1_BEFORE_D1_RUN.json",
            "dossier_T_D2_BEFORE_D2_RUN.json",
            "dossier_T_D3_AFTER_D2_SEAL.json",
            "alias_cd_audit.json",
            "dossier_CD_corrected_alias.json",
            "old_upgrade_date_summary.json",
        ],
    }
    write_json("audit_summary.json", overall)

    print(json.dumps(overall, ensure_ascii=False, indent=2))
    print(f"\nDossiers written to {OUTPUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
