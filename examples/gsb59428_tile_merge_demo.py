#!/usr/bin/env python3
"""GSB1109-PERSONAL-59428 worked example: organized tile merging + coverage.

This script builds the exact small samples from the task brief as real PCD
archives (written and re-read through pypcd4), merges the arrived tiles with
``pypcd4.tilemosaic`` and writes every requested artifact:

Scenario A (2 rows x 4 cols):
    * P-A-LEFT2 covers rows [0,2), cols [0,2) (left two columns, whole height);
    * P-B-TOP234 covers row [0,1), cols [1,4) (top row, 1-based columns 2..4);
    * cell (0,1) is the shared physical sample (same point_id) -> one grid
      point reopened, two sources in the coverage table;
    * cells (1,2),(1,3) were not shot -> bundled template NaN fill, coverage
      marks them not_shot_filled;
    * cell (1,0) is a genuinely measured pixel whose intensity is also NaN,
      keeping its own evidence;
    * a conflict bundle changes the overlap's original sample number and the
      merger reports both raw measurements instead of picking one.

Scenario B (1 row x 3 cells, two rescan tracks + one signed track):
    * TRK-R1 / TRK-R2 each share one translation-candidate group and can land
      on cell 1 (dcol=0) or cell 2 (dcol=1); their original sample numbers are
      101 / 202 and differ;
    * TRK-SIGNED is signed and uniquely sits on cell 3 (col 2, sample 3001,
      real NaN intensity);
    * enumeration gives two feasible crossed alignments and two same-cell
      clashes; the multi-solution per-cell report is written; the official
      PCD is only produced after the handover signs one feasible choice.

Run:
    .venv/bin/python examples/gsb59428_tile_merge_demo.py
    python examples/gsb59428_tile_merge_demo.py --out /tmp/gsb59428
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pypcd4 import Encoding, PointCloud  # noqa: E402
from pypcd4.tilemosaic import (  # noqa: E402
    AlignmentNotUniqueError,
    FillTemplate,
    HandoverSheet,
    MergeConfig,
    Tile,
    TileBundle,
    TrackHandover,
    TranslationCandidate,
    resolve_alignments,
    values_equal_nan_aware,
)

OUT_ROOT = ROOT / "output" / "gsb1109-personal-59428"

MEASUREMENT_FIELDS = ("x", "y", "z", "intensity", "rgb")
TILE_FIELDS = MEASUREMENT_FIELDS + ("point_id",)
TILE_TYPES: Dict[str, Any] = {
    "x": np.float32,
    "y": np.float32,
    "z": np.float32,
    "intensity": np.float32,
    "rgb": np.float32,
    "point_id": np.uint32,
}
FILL_FIELDS = MEASUREMENT_FIELDS


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


class CheckBook:
    def __init__(self) -> None:
        self.checks: List[Check] = []

    def check(self, name: str, condition: bool, detail: object = "") -> bool:
        detail_text = (
            detail
            if isinstance(detail, str)
            else json.dumps(detail, ensure_ascii=False, default=str)
        )
        self.checks.append(Check(name=name, passed=bool(condition), detail=detail_text))
        flag = "PASS" if condition else "FAIL"
        print(f"[{flag}] {name}" + (f" -- {detail_text}" if detail_text and not condition else ""))
        return bool(condition)

    @property
    def all_passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total": len(self.checks),
            "passed": sum(check.passed for check in self.checks),
            "failed": sum(not check.passed for check in self.checks),
            "checks": [
                {"name": check.name, "passed": check.passed, "detail": check.detail}
                for check in self.checks
            ],
        }


def rgb_packed(colors: SequenceTuple) -> np.ndarray:
    return PointCloud.encode_rgb(np.asarray(colors, dtype=np.uint8))


SequenceTuple = List[Tuple[int, int, int]]


def cell_rgb(row: int, col: int) -> Tuple[int, int, int]:
    return (
        min(255, 10 + 200 * row + 10 * col),
        min(255, 30 + 30 * col),
        min(255, 60 + 80 * row + 20 * col),
    )


def cell_values(row: int, col: int) -> Dict[str, Any]:
    return {
        "x": float(col),
        "y": float(row),
        "z": round(0.5 + 0.1 * row + 0.05 * col, 3),
        "intensity": float(row * 10 + col + 0.25),
        "rgb": cell_rgb(row, col),
        "point_id": row * 4 + col,
    }


def write_pcd(
    path: Path,
    width: int,
    height: int,
    columns: Dict[str, np.ndarray],
    fields: Tuple[str, ...],
) -> PointCloud:
    arrays = [np.asarray(columns[name], dtype=TILE_TYPES.get(name, np.float32)) for name in fields]
    types = [TILE_TYPES.get(name, np.float32) for name in fields]
    cloud = PointCloud.from_points(arrays, fields, types)
    cloud.metadata = cloud.metadata.derive(
        width=width,
        height=height,
        points=width * height,
        data=Encoding.BINARY,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    cloud.save(path, encoding=Encoding.BINARY)
    return cloud


def build_template(bundle_dir: Path, template_name: str = "fill_template.pcd") -> FillTemplate:
    template_path = bundle_dir / template_name
    columns = {name: np.array([np.nan], dtype=np.float32) for name in FILL_FIELDS}
    write_pcd(template_path, 1, 1, columns, FILL_FIELDS)
    return FillTemplate.from_pcd(template_path, template_id="bundle-small-template-nan")


def nan_bits(value: object) -> Optional[int]:
    try:
        return struct.unpack("<I", np.float32(value).tobytes())[0]
    except (TypeError, ValueError):
        return None


def float_field_ok(actual: object, expected: object, tol: float = 1e-6) -> bool:
    """Float32 round-trip aware comparison; NaN compares equal to NaN."""

    actual_native = actual.item() if isinstance(actual, np.generic) else actual
    expected_native = expected.item() if isinstance(expected, np.generic) else expected
    try:
        actual_float = float(actual_native)
        expected_float = float(expected_native)
    except (TypeError, ValueError):
        return actual_native == expected_native
    if np.isnan(actual_float) and np.isnan(expected_float):
        return True
    return bool(np.isclose(actual_float, expected_float, rtol=tol, atol=tol))


def run_scenario_a(out_root: Path, book: CheckBook) -> None:  # noqa: PLR0915 - end-to-end scenario script
    print("\n=== Scenario A: 2x4 organized tile merge ===")
    scenario_dir = out_root / "scenario_a"
    bundle_dir = scenario_dir / "bundle"
    tiles_dir = bundle_dir / "tiles"
    tiles_dir.mkdir(parents=True, exist_ok=True)

    # --- Tile P-A-LEFT2: rows [0,2), cols [0,2), 2x2 organized -------------
    a_cells = [(0, 0), (0, 1), (1, 0), (1, 1)]  # row-major over the 2x2 tile
    a_columns: Dict[str, np.ndarray] = {
        name: np.array(
            [cell_values(r, c)[name] if name != "rgb" else 0 for r, c in a_cells],
            dtype=TILE_TYPES[name],
        )
        for name in TILE_FIELDS
        if name != "rgb"
    }
    a_columns["rgb"] = rgb_packed([cell_values(r, c)["rgb"] for r, c in a_cells])
    # The genuinely measured pixel at bottom-left (1,0) reports NaN intensity.
    a_columns["intensity"][2] = np.float32(np.nan)
    pa_path = tiles_dir / "P-A-LEFT2.pcd"
    write_pcd(pa_path, 2, 2, a_columns, TILE_FIELDS)

    # --- Tile P-B-TOP234: row [0,1), cols [1,4), 1x3 organized ------------
    b_cells = [(0, 1), (0, 2), (0, 3)]
    b_columns: Dict[str, np.ndarray] = {
        name: np.array([cell_values(r, c)[name] for r, c in b_cells], dtype=TILE_TYPES[name])
        for name in TILE_FIELDS
        if name != "rgb"
    }
    b_columns["rgb"] = rgb_packed([cell_values(r, c)["rgb"] for r, c in b_cells])
    pb_path = tiles_dir / "P-B-TOP234.pcd"
    write_pcd(pb_path, 3, 1, b_columns, TILE_FIELDS)

    # The template file is written for the manifest bundle; TileBundle loads it.
    build_template(bundle_dir)

    manifest = {
        "bundle": "gsb1109-scenario-a-2x4",
        "description": "2行4列小样；首件覆盖左边2列，第二件覆盖上排第2-4列(1-based)",
        "grid": {"rows": 2, "cols": 4},
        "identity_field": "point_id",
        "fill_template": "fill_template.pcd",
        "tiles": [
            {
                "part_id": "P-A-LEFT2",
                "file": "tiles/P-A-LEFT2.pcd",
                "row_range": [0, 2],
                "col_range": [0, 2],
                "note": "首件：整张图左边2列（含下排）",
            },
            {
                "part_id": "P-B-TOP234",
                "file": "tiles/P-B-TOP234.pcd",
                "row_range": [0, 1],
                "col_range": [1, 4],
                "note": "第二件：仅上排，1-based 第2到4列",
            },
        ],
    }
    manifest_path = bundle_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # --- Merge through the manifest-driven bundle (real PCD re-read) -------
    bundle = TileBundle.load(manifest_path)
    result = bundle.merge(MergeConfig())
    book.check("a_merge_ok", result.ok, f"conflicts={len(result.conflicts)}")

    official_path = scenario_dir / "mosaic_2x4_official.pcd"
    result.save_cloud(official_path)
    result.write_coverage(scenario_dir, stem="coverage")
    result.write_report(scenario_dir / "merge_report.md", title="场景A：2行4列瓦片合并与覆盖表")

    # Preserve the legacy unorganized concatenation habit.
    legacy = PointCloud.from_list([tile.cloud for tile in bundle.tiles])
    legacy_path = scenario_dir / "legacy_unorganized_concat.pcd"
    legacy.save(legacy_path, encoding=Encoding.BINARY)
    added = bundle.tiles[0].cloud + bundle.tiles[1].cloud
    book.check(
        "a_legacy_unorganized_habit",
        legacy.points == 7
        and legacy.metadata.height == 1
        and added.points == 7
        and added.metadata.height == 1,
        f"from_list points={legacy.points} height={legacy.metadata.height}; "
        f"add points={added.points} height={added.metadata.height}",
    )

    # --- Read the official PCD back and verify the grid --------------------
    official = PointCloud.from_path(official_path)
    book.check(
        "a_official_grid_dimensions",
        official.metadata.width == 4
        and official.metadata.height == 2
        and official.metadata.points == 8,
        f"W={official.metadata.width} H={official.metadata.height} P={official.metadata.points}",
    )

    def official_cell(row: int, col: int) -> Dict[str, Any]:
        index = row * 4 + col
        return {name: official.pc_data[name][index] for name in MEASUREMENT_FIELDS}

    expected_overlap = cell_values(0, 1)
    overlap_back = official_cell(0, 1)
    overlap_scalar_ok = all(
        float_field_ok(overlap_back[name], expected_overlap[name])
        for name in ("x", "y", "z", "intensity")
    )
    overlap_rgb_ok = PointCloud.decode_rgb(official.pc_data["rgb"][1:2])[0].tolist() == list(
        expected_overlap["rgb"]
    )
    book.check(
        "a_overlap_fields_reopened_once",
        overlap_scalar_ok and overlap_rgb_ok,
        {
            "scalar": {name: str(overlap_back[name]) for name in ("x", "y", "z", "intensity")},
            "rgb_decoded": PointCloud.decode_rgb(official.pc_data["rgb"][1:2]).tolist(),
            "rgb_expected": list(expected_overlap["rgb"]),
        },
    )

    coverage = result.coverage
    overlap_record = coverage.cell(0, 1)
    book.check(
        "a_overlap_two_sources_one_coordinate",
        overlap_record.status.value == "duplicate"
        and len(overlap_record.observations) == 2
        and overlap_record.source_parts == ["P-A-LEFT2", "P-B-TOP234"]
        and [o.sample_number for o in overlap_record.observations] == [1, 1]
        and [o.pcd_index for o in overlap_record.observations] == [1, 0],
        overlap_record.to_dict(),
    )

    for cell_pos in [(1, 2), (1, 3)]:
        record = coverage.cell(*cell_pos)
        back = official_cell(*cell_pos)
        book.check(
            f"a_missing_{cell_pos}_template_fill_marked_unshot",
            record.status.value == "not_shot_filled"
            and not record.observations
            and record.filled_from_template
            and all(np.isnan(back[name]) for name in ("x", "y", "z", "intensity", "rgb")),
            record.to_dict(),
        )

    real_nan_record = coverage.cell(1, 0)
    real_nan_back = official_cell(1, 0)
    fill_nan_back = official_cell(1, 2)
    book.check(
        "a_real_measured_nan_has_evidence",
        real_nan_record.status.value == "measured"
        and real_nan_record.observations[0].part_id == "P-A-LEFT2"
        and real_nan_record.observations[0].sample_number == 4
        and "intensity" in real_nan_record.nan_fields
        and np.isnan(real_nan_back["intensity"]),
        real_nan_record.to_dict(),
    )
    book.check(
        "a_same_nan_number_two_evidences",
        np.isnan(real_nan_back["intensity"])
        and np.isnan(fill_nan_back["intensity"])
        and nan_bits(real_nan_back["intensity"]) == nan_bits(fill_nan_back["intensity"]),
        {
            "real_nan_bits": hex(nan_bits(real_nan_back["intensity"]) or 0),
            "fill_nan_bits": hex(nan_bits(fill_nan_back["intensity"]) or 0),
        },
    )
    book.check(
        "a_nan_evidence_classes_distinct",
        {(c.row, c.col) for c in coverage.measured_nan_cells()} == {(1, 0)}
        and coverage.unread_cells() == [(1, 2), (1, 3)],
        {"measured_nan": [(c.row, c.col) for c in coverage.measured_nan_cells()]},
    )

    parts = coverage.parts(bundle.tiles)
    book.check(
        "a_part_query_p-b",
        parts["P-B-TOP234"].observed_cells == [(0, 1), (0, 2), (0, 3)]
        and parts["P-B-TOP234"].shared_cells == [(0, 1)]
        and parts["P-B-TOP234"].unobserved_in_range == [],
        parts["P-B-TOP234"].to_dict(),
    )
    book.check(
        "a_part_query_p-a",
        parts["P-A-LEFT2"].observed_cells == [(0, 0), (0, 1), (1, 0), (1, 1)]
        and parts["P-A-LEFT2"].shared_cells == [(0, 1)],
        parts["P-A-LEFT2"].to_dict(),
    )
    book.check(
        "a_coverage_artifacts",
        (scenario_dir / "coverage.csv").exists()
        and (scenario_dir / "coverage.json").exists()
        and (scenario_dir / "merge_report.md").exists()
        and (scenario_dir / "legacy_unorganized_concat.pcd").exists(),
    )
    csv_rows = (scenario_dir / "coverage.csv").read_text(encoding="utf-8").strip().splitlines()
    book.check(
        "a_coverage_csv_eight_cells", len(csv_rows) == 9, f"{len(csv_rows)} lines incl header"
    )
    report_text = (scenario_dir / "merge_report.md").read_text(encoding="utf-8")
    book.check(
        "a_report_contains_key_evidence",
        all(
            token in report_text
            for token in ["not_shot_filled", "P-A-LEFT2", "P-B-TOP234", "样点号", "未拍"]
        ),
    )


def run_scenario_a_conflict(out_root: Path, book: CheckBook) -> None:
    print("\n=== Scenario A-conflict: overlap with different original point numbers ===")
    scenario_dir = out_root / "scenario_a_conflict"
    bundle_dir = scenario_dir / "bundle"
    tiles_dir = bundle_dir / "tiles"
    tiles_dir.mkdir(parents=True, exist_ok=True)

    a_cells = [(0, 0), (0, 1), (1, 0), (1, 1)]
    a_columns = {
        name: np.array([cell_values(r, c)[name] for r, c in a_cells], dtype=TILE_TYPES[name])
        for name in TILE_FIELDS
        if name != "rgb"
    }
    a_columns["rgb"] = rgb_packed([cell_values(r, c)["rgb"] for r, c in a_cells])
    a_columns["intensity"][2] = np.float32(np.nan)
    pa_path = tiles_dir / "P-A-LEFT2.pcd"
    write_pcd(pa_path, 2, 2, a_columns, TILE_FIELDS)

    # Same physical grid cell, identical measurement fields, but the second
    # archive carries a DIFFERENT original sample number (901 vs 1).
    b_cells = [(0, 1), (0, 2), (0, 3)]
    b_columns = {
        name: np.array([cell_values(r, c)[name] for r, c in b_cells], dtype=TILE_TYPES[name])
        for name in TILE_FIELDS
        if name != "rgb"
    }
    b_columns["rgb"] = rgb_packed([cell_values(r, c)["rgb"] for r, c in b_cells])
    b_columns["point_id"][0] = np.uint32(901)
    pb_path = tiles_dir / "P-B-DIFFERENT-POINT.pcd"
    write_pcd(pb_path, 3, 1, b_columns, TILE_FIELDS)

    build_template(bundle_dir)
    manifest = {
        "grid": {"rows": 2, "cols": 4},
        "identity_field": "point_id",
        "fill_template": "fill_template.pcd",
        "tiles": [
            {
                "part_id": "P-A-LEFT2",
                "file": "tiles/P-A-LEFT2.pcd",
                "row_range": [0, 2],
                "col_range": [0, 2],
            },
            {
                "part_id": "P-B-DIFFERENT-POINT",
                "file": "tiles/P-B-DIFFERENT-POINT.pcd",
                "row_range": [0, 1],
                "col_range": [1, 4],
            },
        ],
    }
    manifest_path = bundle_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    bundle = TileBundle.load(manifest_path)
    result = bundle.merge(MergeConfig())

    book.check(
        "conflict_blocked_official_cloud",
        not result.ok and result.cloud is None and len(result.conflicts) == 1,
        f"ok={result.ok} cloud={result.cloud is not None} conflicts={len(result.conflicts)}",
    )
    conflict = result.conflicts[0]
    book.check(
        "conflict_cell_and_two_raw_measurements",
        (conflict.row, conflict.col) == (0, 1)
        and len(conflict.observations) == 2
        and [o.sample_number for o in conflict.observations] == [1, 901]
        and [o.part_id for o in conflict.observations] == ["P-A-LEFT2", "P-B-DIFFERENT-POINT"],
        conflict.to_dict(),
    )
    book.check(
        "conflict_reason_reports_point_numbers",
        any("样点号不同" in reason and "901" in reason for reason in conflict.conflict_reasons),
        conflict.conflict_reasons,
    )

    report_path = result.write_report(
        scenario_dir / "conflict_report.md", title="场景A冲突：重叠格两份点号不同的原测报告"
    )
    report_json = scenario_dir / "conflict_report.json"
    report_json.write_text(
        json.dumps(
            {
                "ok": result.ok,
                "rule": "先报这格的两次原测，不能挑前一次凑成完整图",
                "conflicts": [cell.to_dict() for cell in result.conflicts],
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    report_text = report_path.read_text(encoding="utf-8")
    book.check(
        "conflict_report_traces_both_originals",
        "P-A-LEFT2" in report_text
        and "P-B-DIFFERENT-POINT" in report_text
        and "901" in report_text
        and "#1" in report_text
        and "不挑选前一次" in report_text,
    )
    book.check(
        "conflict_bundle_has_no_official_pcd",
        not list(scenario_dir.glob("*official*.pcd")),
        [p.name for p in scenario_dir.glob("*.pcd")],
    )


def build_scenario_b_tiles(bundle_dir: Path) -> Tuple[List[Tile], HandoverSheet, FillTemplate]:
    tiles_dir = bundle_dir / "tiles"
    tiles_dir.mkdir(parents=True, exist_ok=True)
    fill_template = build_template(bundle_dir)

    # Signed track: unique position, only cell 3 (col 2). Real NaN intensity.
    signed_columns: Dict[str, np.ndarray] = {
        "x": np.array([2.0], dtype=np.float32),
        "y": np.array([0.0], dtype=np.float32),
        "z": np.array([0.9], dtype=np.float32),
        "intensity": np.array([np.nan], dtype=np.float32),
        "point_id": np.array([3001], dtype=np.uint32),
    }
    signed_columns["rgb"] = rgb_packed([(255, 0, 0)])
    signed_path = tiles_dir / "P-SGN-CELL3.pcd"
    write_pcd(signed_path, 1, 1, signed_columns, TILE_FIELDS)

    # Rescan track R1: own origin sample number 101, real NaN intensity.
    r1_columns: Dict[str, np.ndarray] = {
        "x": np.array([0.0], dtype=np.float32),
        "y": np.array([0.0], dtype=np.float32),
        "z": np.array([1.0], dtype=np.float32),
        "intensity": np.array([np.nan], dtype=np.float32),
        "point_id": np.array([101], dtype=np.uint32),
    }
    r1_columns["rgb"] = rgb_packed([(0, 255, 0)])
    r1_path = tiles_dir / "P-R1-TRACK.pcd"
    write_pcd(r1_path, 1, 1, r1_columns, TILE_FIELDS)

    # Rescan track R2: own origin sample number 202; fields differ slightly.
    r2_columns: Dict[str, np.ndarray] = {
        "x": np.array([0.0], dtype=np.float32),
        "y": np.array([0.0], dtype=np.float32),
        "z": np.array([1.25], dtype=np.float32),
        "intensity": np.array([np.nan], dtype=np.float32),
        "point_id": np.array([202], dtype=np.uint32),
    }
    r2_columns["rgb"] = rgb_packed([(0, 200, 255)])
    r2_path = tiles_dir / "P-R2-TRACK.pcd"
    write_pcd(r2_path, 1, 1, r2_columns, TILE_FIELDS)

    signed_tile = Tile.from_pcd(
        "P-SGN-CELL3",
        signed_path,
        (0, 1),
        (2, 3),
        track_id="TRK-SIGNED",
        candidate_id="FIXED-CELL3",
    )
    r1_tile = Tile.from_pcd(
        "P-R1-TRACK",
        r1_path,
        (0, 1),
        (0, 1),
        track_id="TRK-R1",
    )
    r2_tile = Tile.from_pcd(
        "P-R2-TRACK",
        r2_path,
        (0, 1),
        (0, 1),
        track_id="TRK-R2",
    )

    handover = HandoverSheet(
        [
            TrackHandover(
                track_id="TRK-SIGNED",
                signed=True,
                candidates=(
                    TranslationCandidate("FIXED-CELL3", 0, 0, "已签轨次位置唯一：固定第3格"),
                ),
            ),
            TrackHandover(
                track_id="TRK-R1",
                candidates=(
                    TranslationCandidate("R1-C1", 0, 0, "平移编号 C1：贴合固定边→第1格(c=0)"),
                    TranslationCandidate("R1-C2", 0, 1, "平移编号 C2：同轨共用→第2格(c=1)"),
                ),
            ),
            TrackHandover(
                track_id="TRK-R2",
                candidates=(
                    TranslationCandidate("R2-C1", 0, 0, "平移编号 C1：贴合固定边→第1格(c=0)"),
                    TranslationCandidate("R2-C2", 0, 1, "平移编号 C2：同轨共用→第2格(c=1)"),
                ),
            ),
        ]
    )
    handover.write_json(bundle_dir / "handover.json")
    return [signed_tile, r1_tile, r2_tile], handover, fill_template


def run_scenario_b(out_root: Path, book: CheckBook) -> None:  # noqa: PLR0915 - end-to-end scenario script
    print("\n=== Scenario B: two rescan tracks with shared translation candidates ===")
    scenario_dir = out_root / "scenario_b"
    bundle_dir = scenario_dir / "bundle"
    bundle_dir.mkdir(parents=True, exist_ok=True)

    tiles, handover, fill_template = build_scenario_b_tiles(bundle_dir)
    signed_tile, r1_tile, r2_tile = tiles

    report = resolve_alignments(
        tiles, (1, 3), handover, fill_template=fill_template, config=MergeConfig()
    )
    report.write_markdown(
        scenario_dir / "alignment_report.md", title="场景B：两条重扫轨次平移候选多解报告"
    )
    report.write_json(scenario_dir / "alignment_report.json")

    feasible = report.feasible_assignments()
    book.check(
        "b_four_assignments_two_feasible",
        len(report.assignments) == 4 and len(feasible) == 2 and report.conclusion() == "multiple",
        {
            "assignments": [
                {
                    "index": a.index,
                    "label": a.label,
                    "feasible": a.feasible,
                    "conflicts": [(c.row, c.col) for c in a.result.conflicts],
                }
                for a in report.assignments
            ]
        },
    )

    # Single track with either candidate passes on its own.
    single_r1 = resolve_alignments([signed_tile, r1_tile], (1, 3), handover, fill_template)
    single_r2 = resolve_alignments([signed_tile, r2_tile], (1, 3), handover, fill_template)
    book.check(
        "b_single_track_either_choice_passes",
        all(a.feasible for a in single_r1.assignments)
        and all(a.feasible for a in single_r2.assignments)
        and len(single_r1.assignments) == 2
        and len(single_r2.assignments) == 2,
        {
            "r1": [(a.label, a.feasible) for a in single_r1.assignments],
            "r2": [(a.label, a.feasible) for a in single_r2.assignments],
        },
    )

    # Same-cell choices clash with different origin sample numbers.
    clash_c0 = report.assignments[0]  # R1=C1, R2=C1 -> both at cell 1 (c=0)
    clash_c1 = report.assignments[3]  # R1=C2, R2=C2 -> both at cell 2 (c=1)
    book.check(
        "b_same_choice_clashes_cell1",
        not clash_c0.feasible
        and [(c.row, c.col) for c in clash_c0.result.conflicts] == [(0, 0)]
        and [o.sample_number for o in clash_c0.result.coverage.cell(0, 0).observations]
        == [101, 202]
        and any(
            "样点号不同" in reason and "101" in reason and "202" in reason
            for c in clash_c0.result.conflicts
            for reason in c.conflict_reasons
        ),
        clash_c0.result.conflicts[0].to_dict() if clash_c0.result.conflicts else None,
    )
    clash_cell = clash_c0.result.coverage.cell(0, 0)
    book.check(
        "b_nan_equals_nan_in_field_check",
        clash_cell.field_consistency.get("intensity") is True
        and clash_cell.field_consistency.get("z") is False
        and clash_cell.field_consistency.get("rgb") is False,
        clash_cell.field_consistency,
    )
    book.check(
        "b_same_choice_clashes_cell2",
        not clash_c1.feasible
        and [(c.row, c.col) for c in clash_c1.result.conflicts] == [(0, 1)]
        and [o.sample_number for o in clash_c1.result.coverage.cell(0, 1).observations]
        == [101, 202],
    )
    # Unphotographed cell in the clash assignments produces no constraint.
    empty_in_clash0 = clash_c0.result.coverage.cell(0, 1)
    book.check(
        "b_unshot_cell_no_constraint",
        not empty_in_clash0.observations
        and empty_in_clash0.status.value == "not_shot_filled"
        and [c for c in clash_c0.result.conflicts if (c.row, c.col) == (0, 1)] == [],
    )

    # Multi-solution per-cell view.
    views = {(v["row"], v["col"]): v for v in report.cell_views()}
    book.check(
        "b_multisolution_cell_dependency",
        views[(0, 0)]["candidate_dependent_sources"] is True
        and views[(0, 1)]["candidate_dependent_sources"] is True
        and views[(0, 2)]["candidate_dependent_sources"] is False
        and views[(0, 2)]["per_assignment"][0]["sources"][0]["sample_number"] == 3001,
    )

    report_text = (scenario_dir / "alignment_report.md").read_text(encoding="utf-8")
    report_json = json.loads((scenario_dir / "alignment_report.json").read_text(encoding="utf-8"))
    book.check(
        "b_report_artifacts_and_trace",
        report_json["conclusion"] == "multiple"
        and all(
            token in report_text
            for token in [
                "多解逐格报告",
                "NaN 与 NaN 视为相等",
                "TRK-SIGNED",
                "101",
                "202",
                "3001",
                "按原部件追索差异",
                "publish_official",
            ]
        ),
    )

    # Draft PCDs for the two feasible crossed alignments (clearly drafts).
    drafts_dir = scenario_dir / "drafts"
    drafts_dir.mkdir(exist_ok=True)
    draft_info: List[Dict[str, Any]] = []
    for assignment in feasible:
        draft_pcd = drafts_dir / f"draft_assignment_{assignment.index}.pcd"
        assignment.result.save_cloud(draft_pcd)
        assignment.result.write_coverage(drafts_dir, stem=f"coverage_assignment_{assignment.index}")
        readback = PointCloud.from_path(draft_pcd)
        draft_info.append(
            {
                "index": assignment.index,
                "label": assignment.label,
                "width": readback.metadata.width,
                "height": readback.metadata.height,
            }
        )
    (drafts_dir / "README.md").write_text(
        "# 候选草稿（非正式 PCD）\n\n"
        "这两个 PCD 分别对应两条重扫轨次的两个可行交叉对齐；在交接单签认唯一组合前，"
        "它们只是多解候选草稿。正式成果为上级目录的 `official_roll_1x3.pcd`。\n",
        encoding="utf-8",
    )
    book.check(
        "b_two_draft_grids",
        len(draft_info) == 2 and all(d["width"] == 3 and d["height"] == 1 for d in draft_info),
        draft_info,
    )

    # Gate: no unique alignment and no signed choice -> official PCD refused.
    gate_blocked = False
    gate_detail = ""
    try:
        report.publish_official()
    except AlignmentNotUniqueError as exc:
        gate_blocked = True
        gate_detail = str(exc)
    book.check("b_gate_refuses_without_signoff", gate_blocked, gate_detail)

    # Simulate the handover signing one feasible crossed combination.
    signed_choice = {"TRK-R1": "R1-C1", "TRK-R2": "R2-C2"}  # assignment index 1
    decision_path = scenario_dir / "signed_choice.json"
    decision_path.write_text(
        json.dumps(
            {
                "signed_by": "cleaning-handover-demo",
                "choice": signed_choice,
                "rationale": (
                    "演示：多解中由交接单签认交叉组合 R1→第1格、R2→第2格；已签轨次固定第3格"
                ),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    official_result = report.publish_official(signed_choice)
    official_path = scenario_dir / "official_roll_1x3.pcd"
    official_result.save_cloud(official_path)
    official_result.write_coverage(scenario_dir, stem="coverage_official")
    official_result.write_report(
        scenario_dir / "official_report.md", title="场景B正式 PCD：签认候选组合后的全卷对齐"
    )

    official = PointCloud.from_path(official_path)
    book.check(
        "b_official_grid",
        official.metadata.width == 3
        and official.metadata.height == 1
        and official.metadata.points == 3,
        f"W={official.metadata.width} H={official.metadata.height}",
    )
    c0 = {name: official.pc_data[name][0] for name in MEASUREMENT_FIELDS}
    c1 = {name: official.pc_data[name][1] for name in MEASUREMENT_FIELDS}
    c2 = {name: official.pc_data[name][2] for name in MEASUREMENT_FIELDS}
    book.check(
        "b_official_cell_placement",
        values_equal_nan_aware(c0["z"], np.float32(1.0))
        and PointCloud.decode_rgb(official.pc_data["rgb"][0:1])[0].tolist() == [0, 255, 0]
        and np.isnan(c0["intensity"])
        and values_equal_nan_aware(c1["z"], np.float32(1.25))
        and PointCloud.decode_rgb(official.pc_data["rgb"][1:2])[0].tolist() == [0, 200, 255]
        and np.isnan(c1["intensity"])
        and values_equal_nan_aware(c2["z"], np.float32(0.9))
        and PointCloud.decode_rgb(official.pc_data["rgb"][2:3])[0].tolist() == [255, 0, 0]
        and np.isnan(c2["intensity"]),
        {
            "c0_z": str(c0["z"]),
            "c1_z": str(c1["z"]),
            "c2_z": str(c2["z"]),
            "c0_int_nan": bool(np.isnan(c0["intensity"])),
            "c2_int_nan": bool(np.isnan(c2["intensity"])),
        },
    )
    official_cov = official_result.coverage
    book.check(
        "b_official_sources",
        [o.sample_number for o in official_cov.cell(0, 0).observations] == [101]
        and [o.sample_number for o in official_cov.cell(0, 1).observations] == [202]
        and [o.sample_number for o in official_cov.cell(0, 2).observations] == [3001]
        and official_cov.unread_cells() == []
        and official_cov.repeated_cells() == [],
    )


def write_index_and_verification(out_root: Path, book: CheckBook) -> None:
    verification_path = out_root / "verification_report.json"
    verification_path.write_text(
        json.dumps(book.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    index_md = """# GSB1109-PERSONAL-59428 瓦片合样例产物索引

本目录由 `examples/gsb59428_tile_merge_demo.py` 用仓库内 `pypcd4.tilemosaic` 生成，
所有 PCD 均经 pypcd4 写出并重新读回核验。复现：

```shell
.venv/bin/python examples/gsb59428_tile_merge_demo.py
```

## 场景 A：2 行 4 列小样（首件左 2 列；第二件上排第 2–4 列）

- 输入存档与随档小模板：`scenario_a/bundle/manifest.json`、`scenario_a/bundle/tiles/`、
  `scenario_a/bundle/fill_template.pcd`
- 正式二维网格 PCD（WIDTH=4 HEIGHT=2 POINTS=8，含 x/y/z/intensity/rgb）：
  `scenario_a/mosaic_2x4_official.pcd`
- 覆盖表（CSV/JSON，逐格状态、来源部件、档内点号、样点号、字段一致性、NaN 证据）：
  `scenario_a/coverage.csv`、`scenario_a/coverage.json`
- 中文合并报告（含按部件号查询与汇总）：`scenario_a/merge_report.md`
- 原有不组织合并习惯产物（HEIGHT=1，7 点）：`scenario_a/legacy_unorganized_concat.pcd`

关键结论：重叠格 `(0,1)` 两份样点号均为 1、字段一致 → 正式 PCD 只重开一份坐标，
覆盖表登记 `P-A-LEFT2#档内点号1` 与 `P-B-TOP234#档内点号0` 两份来源；
下排第 3、4 列 `(1,2),(1,3)` 未拍，写入小模板 NaN 填充但覆盖表记 `not_shot_filled`；
`(1,0)` 是真实采到且 intensity 同为 NaN 的像素（样点号 4），状态 `measured` 并保留证据。

## 场景 A 冲突变体：重叠格两份点号不同

- 报告（先报 `(0,1)` 格两次原测，不挑前一次）：`scenario_a_conflict/conflict_report.md`、
  `scenario_a_conflict/conflict_report.json`
- 该束不产出正式 PCD（`merge` 结果 `cloud=None`）。第二件重叠点样点号改为 901，
  与首件的 1 冲突，报告逐字段列出两份原测。

## 场景 B：两条重扫轨次 + 已签轨次（一行三格，平移候选）

- 交接单（每轨一组共用候选编号）：`scenario_b/bundle/handover.json`
- 多解逐格报告（4 个候选组合、2 个可行交叉解、同选一格冲突、NaN=NaN、候选依赖、按部件追索）：
  `scenario_b/alignment_report.md`、`scenario_b/alignment_report.json`
- 两个可行解的候选草稿 PCD/覆盖表（明确非正式）：`scenario_b/drafts/`
- 交接单签认选择：`scenario_b/signed_choice.json`
- 签认后才产出的正式 PCD 与覆盖表：`scenario_b/official_roll_1x3.pcd`、
  `scenario_b/coverage_official.csv`、`scenario_b/coverage_official.json`、
  `scenario_b/official_report.md`

关键结论：`TRK-R1`(样点号101) 与 `TRK-R2`(样点号202) 各可放第 1/第 2 格；
单轨任一选择均可行；两轨同选一格（组合 #0/#3）在 `(0,0)` 或 `(0,1)` 出现不同原点号冲突；
交叉组合 #1/#2 为两个多解；已签 `TRK-SIGNED`(样点号3001) 固定第 3 格；
未拍格不产生约束，真实 NaN（R1/R2/SIGNED 的 intensity）仍参与样点号核验。
未签认时 `publish_official()` 抛出 `AlignmentNotUniqueError`，签认 `R1-C1 + R2-C2` 后才出正式 PCD。

## 自验证

- 机器可读核验结果（每项要求一条 PASS/FAIL）：`verification_report.json`
"""
    (out_root / "INDEX.md").write_text(index_md, encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT_ROOT, help="output root directory")
    args = parser.parse_args(argv)

    out_root = args.out
    out_root.mkdir(parents=True, exist_ok=True)
    book = CheckBook()

    run_scenario_a(out_root, book)
    run_scenario_a_conflict(out_root, book)
    run_scenario_b(out_root, book)
    write_index_and_verification(out_root, book)

    print(f"\nArtifacts written under: {out_root}")
    print(f"Checks: {book.to_dict()['passed']}/{book.to_dict()['total']} passed")
    if not book.all_passed:
        failed = [check.name for check in book.checks if not check.passed]
        print("FAILED checks: " + ", ".join(failed))
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
