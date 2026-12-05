#!/usr/bin/env python3
"""Generate the ``case/dinf_pysheds`` fixture from the shipped pysheds DEM.

The split proportions on the two edges leaving junction ``J_D`` are computed
by pysheds' D-infinity machinery (angle grid + ``angle_to_d8``) on
``data/dem.tif``.  Per-edge minute travel times are the sealed original-edge
attributes declared here (the task supplies both ingredients separately).

Run from the repository root with the project virtualenv::

    .venv/bin/python tools/make_dinf_fixture.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from rainreplay.dinf import compute_dinf_splits, pick_balanced_split, split_table_rows


def main() -> int:
    dem_path = REPO_ROOT / "data" / "dem.tif"
    case_dir = REPO_ROOT / "case" / "dinf_pysheds"
    incoming = case_dir / "incoming"
    pages_dir = incoming / "rain_pages"
    corrections_dir = case_dir / "corrections"
    pages_dir.mkdir(parents=True, exist_ok=True)
    corrections_dir.mkdir(parents=True, exist_ok=True)

    splits = compute_dinf_splits(dem_path)
    if not splits:
        raise RuntimeError("pysheds D-infinity produced no split cells")
    selected = pick_balanced_split(splits, seed_index=0)
    provenance = selected.provenance("data/dem.tif")

    candidates = sorted(splits, key=lambda item: (abs(item.proportion0 - 0.5), item.row, item.col))[:25]
    with open(case_dir / "dinf_proportions_candidates.csv", "w", encoding="utf-8", newline="") as handle:
        import csv

        writer = csv.DictWriter(handle, fieldnames=list(split_table_rows(candidates)[0].keys()))
        writer.writeheader()
        writer.writerows(split_table_rows(candidates))
    with open(case_dir / "dinf_provenance.json", "w", encoding="utf-8") as handle:
        json.dump({"selected": provenance, "total_split_cells": len(splits)}, handle,
                  ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")

    edge0_source = {
        "method": "pysheds Grid.flowdir(routing='dinf') + Grid.angle_to_d8",
        "dem": "data/dem.tif",
        "source_cell": {"row": selected.row, "col": selected.col},
        "angle_rad": round(selected.angle_rad, 9),
        "direction_code": selected.code0,
        "direction": provenance["edge0"]["direction"],
        "target_cell": {"row": selected.target0_row, "col": selected.target0_col},
        "proportion": round(selected.proportion0, 9),
    }
    edge1_source = {
        **edge0_source,
        "direction_code": selected.code1,
        "direction": provenance["edge1"]["direction"],
        "target_cell": {"row": selected.target1_row, "col": selected.target1_col},
        "proportion": round(selected.proportion1, 9),
    }

    graph = {
        "schema_version": "1.0",
        "case_id": "dinf_pysheds",
        "description": (
            "pysheds D-infinity 实流比例分流案：源 D 的 10 单位在分流节点 J_D"
            f"（DEM 单元格 r{selected.row} c{selected.col}，角 {selected.angle_rad:.4f} rad）"
            f"按 pysheds 比例 {selected.proportion0:.6f}/{selected.proportion1:.6f} "
            "分到 R0/R1 两个监测口；G 在不相交分支 G→Q2。更正 D 10→4。"
        ),
        "nodes": [
            {"id": "D", "kind": "source", "label": "原入雨源 D（值班序 1，D-infinity 分流主源）"},
            {"id": "G", "kind": "source", "label": "原入雨源 G（值班序 2，不相交分支）"},
            {"id": "J_D", "kind": "junction",
             "label": f"D-infinity 分流节点（pysheds 单元格 row={selected.row}, col={selected.col}）"},
            {"id": "R0", "kind": "port", "label": f"监测口 R0（D-inf 边0 方向 {provenance['edge0']['direction']}）",
             "capacity_per_minute": 100.0},
            {"id": "R1", "kind": "port", "label": f"监测口 R1（D-inf 边1 方向 {provenance['edge1']['direction']}）",
             "capacity_per_minute": 100.0},
            {"id": "Q2", "kind": "port", "label": "监测口 Q2（G 分支）", "capacity_per_minute": 100.0},
        ],
        "edges": [
            {"id": "e_DJ", "src": "D", "dst": "J_D", "minutes": 1, "proportion": 1.0,
             "proportion_source": {"method": "scenario_original_edge", "note": "源到分流节点原边，耗时 1 分钟"}},
            {"id": "e_JR0", "src": "J_D", "dst": "R0", "minutes": 2,
             "proportion": round(selected.proportion0, 9),
             "proportion_source": edge0_source},
            {"id": "e_JR1", "src": "J_D", "dst": "R1", "minutes": 3,
             "proportion": round(selected.proportion1, 9),
             "proportion_source": edge1_source},
            {"id": "e_GQ2", "src": "G", "dst": "Q2", "minutes": 2, "proportion": 1.0,
             "proportion_source": {"method": "scenario_original_edge", "note": "G 的独立原边，耗时 2 分钟"}},
        ],
        "duty_order": {"D": 1, "G": 2},
    }
    with open(incoming / "graph.json", "w", encoding="utf-8") as handle:
        json.dump(graph, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")

    pages = {
        "D.json": {
            "page_id": "RAIN-PAGE-D-001", "source_id": "D", "amount": 10,
            "rain_minute": 0, "unit": "单位雨量",
            "page_note": "D-infinity 分流案原雨量页（首版读取，封档后不再打开）",
        },
        "G.json": {
            "page_id": "RAIN-PAGE-G-001", "source_id": "G", "amount": 4,
            "rain_minute": 0, "unit": "单位雨量",
            "page_note": "不相交分支 G 的原雨量页（更正轮按旧回条交）",
        },
    }
    for filename, payload in pages.items():
        with open(pages_dir / filename, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")

    correction = {
        "correction_id": "CORR-D-02",
        "page_id": "CORR-PAGE-D-02",
        "source_id": "D",
        "old_amount": 10,
        "new_amount": 4,
        "unit": "单位雨量",
        "note": "更正页：D 的雨量由 10 改为 4；D-infinity 两条原边交接量应按同一实流比例缩放，G 分支不变。",
    }
    with open(corrections_dir / "corr_D_10_to_4.json", "w", encoding="utf-8") as handle:
        json.dump(correction, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")

    oracle = {
        "selected_cell": {"row": selected.row, "col": selected.col},
        "p0": selected.proportion0,
        "p1": selected.proportion1,
        "v1": {
            "D_R0_at_minute_3_amount": 10 * selected.proportion0,
            "D_R1_at_minute_4_amount": 10 * selected.proportion1,
            "G_Q2_at_minute_2_amount": 4,
        },
        "v2": {
            "D_R0_at_minute_3_amount": 4 * selected.proportion0,
            "D_R1_at_minute_4_amount": 4 * selected.proportion1,
            "G_Q2_at_minute_2_amount": 4,
        },
    }
    with open(case_dir / "expected_oracle.json", "w", encoding="utf-8") as handle:
        json.dump(oracle, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")

    print(f"selected D-inf split cell r={selected.row} c={selected.col} "
          f"p0={selected.proportion0:.9f} p1={selected.proportion1:.9f} "
          f"(split cells total={len(splits)})")
    print(f"wrote fixture under {case_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
