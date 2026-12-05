"""Serialize solver results into machine-readable evidence and a Chinese report."""

from __future__ import annotations

import csv
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .grids import FlowGrid, format_cell
from .roster import Roster
from .solver import SolveResult

CN_NUM = "一二三四五六七八九十"


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _trace_rows(trace) -> list[dict[str, Any]]:
    return [
        {
            "step": i,
            "row": step.row,
            "col": step.col,
            "gid": step.gid,
            "x": step.x,
            "y": step.y,
            "code": step.code,
            "direction": step.direction,
        }
        for i, step in enumerate(trace.path)
    ]


def result_to_jsonable(roster: Roster, grids: dict[str, FlowGrid], result: SolveResult) -> dict[str, Any]:
    ref = grids[roster.grid_ref]
    assignment = []
    for probe in roster.probes:
        cand = result.assignment.get(probe.id)
        if cand is None:
            assignment.append({"probe": probe.id, "label": probe.label, "assigned": None})
            continue
        mx, my = ref.center_xy(probe.nominal_row, probe.nominal_col)
        metres = ref.displacement_metres(probe.nominal_row, probe.nominal_col, cand.row, cand.col)
        if metres is None and roster.meta.get("coordinate_units") == "meters":
            metres = cand.cost
        assignment.append({
            "probe": probe.id,
            "label": probe.label,
            "nominal": {
                "row": probe.nominal_row,
                "col": probe.nominal_col,
                "grid": format_cell(probe.nominal_row, probe.nominal_col),
                "gid": probe.nominal_row * ref.ncols + probe.nominal_col + 1,
                "x": mx,
                "y": my,
            },
            "assigned": cand.as_dict(),
            "displacement_crs_units": cand.cost,
            "displacement_metres": metres,
        })

    def outcomes_json(outcomes) -> list[dict[str, Any]]:
        out = []
        for oc in outcomes:
            out.append({
                "constraint": oc.id,
                "type": oc.kind,
                "a": oc.a,
                "b": oc.b,
                "ok": oc.ok,
                "versions": [
                    {
                        "version": vc.version,
                        "ok": vc.ok,
                        "detail": vc.detail,
                        "overlap_upstream_cells": vc.overlap,
                        "catchment_a_size": vc.catch_a,
                        "catchment_b_size": vc.catch_b,
                        "trace": _trace_rows(vc.trace) if vc.trace is not None else None,
                    }
                    for vc in oc.versions
                ],
            })
        return out

    baseline = []
    for probe in roster.probes:
        cand = result.baseline.get(probe.id)
        if cand is not None:
            baseline.append({"probe": probe.id, "nearest": cand.as_dict(), "cost": cand.cost})

    diagnosis = None
    if result.diagnosis is not None:
        diagnosis = {
            "stuck_constraint_ids": result.diagnosis.stuck_constraint_ids,
            "season_dump_version": result.diagnosis.season_dump_version,
            "season_dump_text": result.diagnosis.season_dump_text,
            "notes": result.diagnosis.notes,
            "pair_diagnostics": [
                {
                    "constraint": pd.constraint_id,
                    "type": pd.kind,
                    "a": pd.a,
                    "b": pd.b,
                    "feasible_pairs": pd.feasible_pairs,
                    "stuck": pd.stuck,
                    "pairs": pd.pair_rows,
                }
                for pd in result.diagnosis.pair_diagnoses
            ],
        }

    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "scenario": roster.name,
        "status": result.status,
        "distance_metric": roster.distance_metric,
        "coordinate_units": roster.meta.get("coordinate_units", "crs"),
        "total_displacement_crs_units": result.total_cost,
        "search": {
            "nodes": result.nodes,
            "elapsed_seconds": round(result.elapsed_seconds, 6),
            "tie_key": list(result.tie_key),
        },
        "grids": {
            key: {
                "source": str(grid.source_path),
                "sha256": sha256_file(grid.source_path) if grid.source_path and Path(grid.source_path).exists() else None,
                "shape": [grid.nrows, grid.ncols],
                "affine": list(grid.affine),
                "crs": grid.crs,
                "nodata": grid.nodata,
            }
            for key, grid in grids.items()
        },
        "assignment": assignment,
        "constraint_checks": outcomes_json(result.constraint_outcomes),
        "baseline_nearest": baseline,
        "baseline_constraint_checks": outcomes_json(result.baseline_outcomes),
        "baseline_duplicate_groups": result.baseline_duplicates,
        "empty_domains": result.empty_domains,
        "diagnosis": diagnosis,
    }


def _write_trace_csvs(result: SolveResult, traces_dir: Path) -> list[str]:
    traces_dir.mkdir(parents=True, exist_ok=True)
    names = []
    for oc in result.constraint_outcomes:
        for vc in oc.versions:
            if vc.trace is None:
                continue
            fname = f"{oc.id}__{vc.version}.csv"
            path = traces_dir / fname
            with open(path, "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=[
                    "step", "row", "col", "gid", "x", "y", "code", "direction"])
                writer.writeheader()
                writer.writerows(_trace_rows(vc.trace))
            names.append(fname)
    return names


def _rel(path: Path) -> str:
    try:
        return os.path.relpath(path, Path.cwd())
    except ValueError:
        return str(path)


def build_markdown_report(
    roster: Roster,
    grids: dict[str, FlowGrid],
    result: SolveResult,
    trace_names: list[str],
    outdir: Path,
) -> str:
    ref = grids[roster.grid_ref]
    lines: list[str] = []
    section = 0

    def heading(title: str) -> None:
        nonlocal section
        section += 1
        lines.append(f"## {CN_NUM[section - 1]}、{title}")
        lines.append("")

    add = lines.append

    add(f"# 探头格号分配报告：{roster.name}")
    add("")
    add(f"- 生成时间（UTC）：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}")
    add(f"- 求解状态：**{result.status}**；搜索节点 {result.nodes}，用时 {result.elapsed_seconds:.3f} s")
    unit_label = "米（本地直角坐标）" if roster.meta.get("coordinate_units") == "meters" else "栅格 CRS 坐标单位"
    add(f"- 位移口径：名册格号与候选格均取栅格仿射变换的**格心真实坐标**，按欧氏距离求和（{unit_label}）；同一格全探头不可重复分配。")
    add("")

    heading("两版流向依据")
    add("| 版本 | 栅格文件 | 形状(行×列) | CRS | 仿射原点/步长 |")
    add("|---|---|---|---|---|")
    for key, grid in grids.items():
        aff = grid.affine
        add(f"| `{key}` | `{_rel(Path(grid.source_path))}` | {grid.nrows}×{grid.ncols} | {grid.crs} | "
            f"origin=({aff.c:.10g},{aff.f:.10g}) step=({aff.a:.10g},{abs(aff.e):.10g}) |")
    add("")
    add("D8 编码采用 pysheds/ESRI 约定：`1=E, 2=SE, 4=S, 8=SW, 16=W, 32=NW, 64=N, 128=NE`；"
        "每条回溯轨迹的逐步原始码见本报告同目录 `traces/` 下 CSV，可直接与原栅格逐格核对。")
    add("")

    if result.status == "optimal":
        heading("最优分配（总位移最小）")
        add("| 探头 | 名册原格号 | 原名册坐标 (x, y) | 分配格号 | 分配坐标 (x, y) | 单处位移 |")
        add("|---|---|---|---|---|---|")
        total_m = 0.0
        for probe in roster.probes:
            cand = result.assignment[probe.id]
            mx, my = ref.center_xy(probe.nominal_row, probe.nominal_col)
            metres = ref.displacement_metres(probe.nominal_row, probe.nominal_col, cand.row, cand.col)
            if metres is None and roster.meta.get("coordinate_units") == "meters":
                metres = cand.cost
            if metres is not None:
                total_m += metres
                disp = f"{cand.cost:.6g}；约 {metres:.1f} m"
            else:
                disp = f"{cand.cost:.6g}"
            add(f"| {probe.id} {probe.label} | {format_cell(probe.nominal_row, probe.nominal_col)} "
                f"(gid {probe.nominal_row * ref.ncols + probe.nominal_col + 1}) | "
                f"({mx:.6f}, {my:.6f}) | **{format_cell(cand.row, cand.col)}** (gid {cand.gid}) | "
                f"({cand.x:.6f}, {cand.y:.6f}) | {disp} |")
        add("")
        add(f"**总位移（优化目标，CRS 坐标单位）= {result.total_cost:.10g}**")
        if roster.meta.get("coordinate_units") != "meters" and any(
            ref.displacement_metres(p.nominal_row, p.nominal_col,
                                    result.assignment[p.id].row,
                                    result.assignment[p.id].col) is not None
            for p in roster.probes
        ):
            add(f"（各行米制位移之和约 {total_m:.1f} m，仅作测绘参考；优化严格按题面要求用本地栅格真实坐标。）")
        add("")

        heading("约束逐版核验（回查原流向）")
        for oc in result.constraint_outcomes:
            add(f"### 约束 `{oc.id}`：{oc.kind}（{oc.a} → {oc.b}）— {'全部版本成立 ✅' if oc.ok else '存在不成立版本 ❌'}")
            add("")
            for vc in oc.versions:
                mark = "成立" if vc.ok else "不成立"
                add(f"- 版本 `{vc.version}`：**{mark}**；{vc.detail}")
                if vc.trace is not None:
                    add(f"  - 实际路径（{len(vc.trace.path)} 格）：`{vc.trace.compact()}`")
            add("")
        if trace_names:
            add("逐步轨迹 CSV（本目录 `traces/`）：" + "、".join(f"`traces/{name}`" for name in trace_names))
            add("")

        heading("最近格各自选择（朴素基线）与约束冲突")
        add("| 探头 | 独立最近候选 | 位移 |")
        add("|---|---|---|")
        for probe in roster.probes:
            cand = result.baseline.get(probe.id)
            if cand:
                add(f"| {probe.id} {probe.label} | {format_cell(cand.row, cand.col)} (gid {cand.gid}) | {cand.cost:.6g} |")
        add("")
        if result.baseline_duplicates:
            add(f"朴素最近选择还出现同格重复分配：{result.baseline_duplicates}（违反同格不可重复）。")
        for oc in result.baseline_outcomes:
            status = "满足" if oc.ok else "**不满足**"
            details = "; ".join(f"{vc.version}:{'OK' if vc.ok else 'FAIL'}({vc.detail})" for vc in oc.versions)
            add(f"- 基线对约束 `{oc.id}`（{oc.a}→{oc.b}）：{status} — {details}")
        add("")
    else:
        heading("未能凑出可行分配")
        if result.empty_domains:
            add(f"以下探头在范围/掩膜/可流向过滤后没有合格候选：{result.empty_domains}")
        else:
            add("所有探头候选组合都无法同时满足全部签单约束（含两版连通/上游不共享与同格互斥）；"
                "卡住的关系、逐候选对的分版本核验以及其中一季的实际 D8 流向见下节，供测绘员核查。")
        add("")

    if result.diagnosis is not None:
        diag = result.diagnosis
        heading("卡住的关系与实际流向（请测绘员核查）")
        if diag.stuck_constraint_ids:
            add("卡住的签单关系：" + ", ".join(f"`{cid}`" for cid in diag.stuck_constraint_ids))
            for note in diag.notes:
                add(f"- {note}")
            add("")
            for pd in diag.pair_diagnoses:
                add(f"### 关系 `{pd.constraint_id}`（{pd.kind}，{pd.a}→{pd.b}）候选对核验")
                add("")
                add("| 上游候选 | 下游候选 | 全部版本 | 分版本明细 |")
                add("|---|---|---|---|")
                for row in pd.pair_rows:
                    vdetail = "; ".join(
                        f"{v}:{'✓' if info['ok'] else '✗'} {info['detail']}"
                        for v, info in row["versions"].items()
                    )
                    add(f"| {row['a_cell']} (gid {row['a_gid']}) | {row['b_cell']} (gid {row['b_gid']}) | "
                        f"{'✓' if row['ok'] else '✗'} | {vdetail} |")
                add("")
            if diag.season_dump_text:
                add(f"### 其中一季（版本 `{diag.season_dump_version}`）的实际 D8 流向码")
                add("")
                add("记号：`A/a` 为卡住关系上游候选（首候选大写），`B/b` 为下游候选；数字为原栅格 D8 码。")
                add("")
                add("```text")
                add(diag.season_dump_text)
                add("```")
                add("")
        else:
            add("关系级候选对均存在跨版本可行组合，但全局分配仍失败（通常是同格互斥/多约束耦合）；"
                "请检查各探头候选域与全局同格限制。")
            add("")

    heading("复算方式")
    add("```bash")
    add(f".venv/bin/python -m probe_placement.cli solve --roster {_rel(roster.path)} --outdir {_rel(outdir)}")
    add("```")
    add("")
    add("第二版 pysheds D8 栅格由 `python -m probe_placement.pipeline` 从 "
         "`data/dem.tif` 经 `fill_depressions -> resolve_flats -> flowdir` 生成，"
         "生成参数与输入哈希见 `reports/grids/season2_generation.json` 与 "
         "`reports/grids/pysheds_crosscheck.json`。")
    add("")
    return "\n".join(lines)


def write_scenario_outputs(
    roster: Roster,
    grids: dict[str, FlowGrid],
    result: SolveResult,
    outdir: str | Path,
) -> dict[str, str]:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    traces_dir = out / "traces"
    trace_names = _write_trace_csvs(result, traces_dir)

    jsonable = result_to_jsonable(roster, grids, result)
    json_path = out / "assignment.json"
    json_path.write_text(json.dumps(jsonable, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_path = out / "assignment.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["probe", "label", "nominal_row", "nominal_col", "nominal_grid",
                         "assigned_row", "assigned_col", "assigned_grid", "assigned_gid",
                         "x", "y", "displacement_crs_units", "displacement_metres"])
        ref = grids[roster.grid_ref]
        for probe in roster.probes:
            cand = result.assignment.get(probe.id)
            if cand is None:
                writer.writerow([probe.id, probe.label, probe.nominal_row, probe.nominal_col,
                                 format_cell(probe.nominal_row, probe.nominal_col), "", "", "", "",
                                 "", "", "", ""])
                continue
            metres = ref.displacement_metres(probe.nominal_row, probe.nominal_col, cand.row, cand.col)
            if metres is None and roster.meta.get("coordinate_units") == "meters":
                metres = cand.cost
            writer.writerow([
                probe.id, probe.label, probe.nominal_row, probe.nominal_col,
                format_cell(probe.nominal_row, probe.nominal_col),
                cand.row, cand.col, format_cell(cand.row, cand.col), cand.gid,
                f"{cand.x:.10f}", f"{cand.y:.10f}", f"{cand.cost:.10f}",
                "" if metres is None else f"{metres:.3f}",
            ])

    md = build_markdown_report(roster, grids, result, trace_names, out)
    md_path = out / "report.md"
    md_path.write_text(md, encoding="utf-8")

    return {
        "json": str(json_path),
        "csv": str(csv_path),
        "markdown": str(md_path),
        "traces_dir": str(traces_dir),
    }
