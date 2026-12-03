"""Organized tile mosaicking with provenance and coverage tables.

The tabletop camera splits one base image into several organized PCD tiles.
Every tile declares the exact half-open ``[row_start, row_end) x
[col_start, col_end)`` rectangle it occupies in the original base grid, and
all tiles share the same fields and field types.

This module reconstructs the base grid without ever filling an unphotographed
cell from a neighbour:

* every measured point is placed back onto its exact ``(row, col)`` cell;
* overlapping cells with agreeing fields collapse to one reopened grid point
  while every source measurement (part id, in-file point index and original
  sample number) is kept in the coverage table;
* cells the camera never read receive the bundled small template fill value
  (the sample uses NaN) but are recorded as ``not_shot_filled``;
* a genuinely measured NaN stays ``measured`` with its own evidence, and NaN
  compares equal to NaN for field-consistency checks;
* overlapping measurements whose original sample numbers disagree are
  reported as a conflict with both raw measurements -- the merger never
  picks the first one to fake a complete image;
* rescan tracks carry shared translation candidates (one candidate id per
  track for all of its tiles).  ``AlignmentResolver`` enumerates the candidate
  combinations, verifies every occupied cell (unphotographed cells impose no
  constraint, measured NaN still participates in sample-number verification)
  and only publishes an official organized PCD when the whole roll is jointly
  alignable (unique solution or an explicit signed choice).

The legacy unorganized merge habits (``PointCloud.__add__`` and
``PointCloud.from_list``) are untouched and remain available.
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass, field, replace
from enum import Enum
from itertools import product
from pathlib import Path
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

import numpy as np

from .pypcd4 import Encoding, PointCloud

PathLike = Union[str, Path]

#: A scalar PCD field value after numpy scalar conversion.
ScalarValue = Union[float, int, str, bool, None]

#: PCD field that carries the original sample/point number (样点号/原点号).
IDENTITY_FIELD_DEFAULT = "point_id"

#: Token used in coverage tables and reports for a NaN numeric value.
NAN_TOKEN = "nan"


class CellStatus(str, Enum):
    """Capture status of one base-grid cell."""

    MEASURED = "measured"
    DUPLICATE = "duplicate"
    NOT_SHOT_FILLED = "not_shot_filled"
    EMPTY = "empty"
    CONFLICT = "conflict"


STATUS_ZH: Dict[CellStatus, str] = {
    CellStatus.MEASURED: "实拍单点",
    CellStatus.DUPLICATE: "实际重复·字段一致",
    CellStatus.NOT_SHOT_FILLED: "未拍·模板填充",
    CellStatus.EMPTY: "未拍·无填充",
    CellStatus.CONFLICT: "重叠冲突·点号/字段不一致",
}

STATUS_MARK: Dict[CellStatus, str] = {
    CellStatus.MEASURED: "●",
    CellStatus.DUPLICATE: "◎",
    CellStatus.NOT_SHOT_FILLED: "░",
    CellStatus.EMPTY: "·",
    CellStatus.CONFLICT: "✖",
}


class TileMosaicError(Exception):
    """Base class for tile mosaicking errors."""


class TileSchemaError(TileMosaicError):
    """Raised when tiles do not share the verified field schema."""


class MosaicConflictError(TileMosaicError):
    """Raised when ``raise_on_conflict`` is set and conflict cells exist."""

    def __init__(self, conflicts: Sequence["CellRecord"]) -> None:
        self.conflicts = list(conflicts)
        descriptions = ", ".join(f"({c.row},{c.col})" for c in conflicts)
        super().__init__(f"Tile overlap conflict(s) at cell(s): {descriptions}")


class AlignmentNotUniqueError(TileMosaicError):
    """Raised when several candidate alignments are feasible and no choice is signed."""

    def __init__(self, feasible_count: int) -> None:
        self.feasible_count = feasible_count
        super().__init__(
            f"{feasible_count} jointly feasible alignments; sign one candidate "
            "combination before publishing the official PCD"
        )


def to_native(value: Union[ScalarValue, np.generic]) -> ScalarValue:
    """Convert a numpy scalar (or anything) to a JSON/CSV-friendly native value."""
    if isinstance(value, np.generic):
        return value.item()
    return value


def values_equal_nan_aware(
    left: Union[ScalarValue, np.generic],
    right: Union[ScalarValue, np.generic],
) -> bool:
    """Compare two field values, treating NaN and NaN as equal.

    Numeric values are compared by value; non-numeric values fall back to
    ordinary equality.  This implements the task rule that a real measured
    NaN and another NaN observation of the same sample are consistent.
    """

    left_native = to_native(left)
    right_native = to_native(right)
    if left_native is None or right_native is None:
        return left_native is right_native
    try:
        left_float = float(left_native)
        right_float = float(right_native)
    except (TypeError, ValueError):
        return bool(left_native == right_native)
    if math.isnan(left_float) and math.isnan(right_float):
        return True
    return left_float == right_float


def json_default(value: object) -> ScalarValue:
    """JSON encoder hook for numpy scalars and paths."""

    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def format_value(value: Union[ScalarValue, np.generic]) -> str:
    """Render a field value for human-readable reports (NaN as ``nan``)."""

    native = to_native(value)
    if isinstance(native, float):
        if math.isnan(native):
            return NAN_TOKEN
        if native == int(native) and abs(native) < 1e15:
            return str(int(native))
        return f"{native:.6g}"
    return str(native)


def display_field_value(
    field_name: str,
    value: Union[ScalarValue, np.generic],
) -> str:
    """Render a report cell, decoding pypcd4 bit-packed ``rgb`` to ``rgb(r,g,b)``.

    The machine-readable JSON/CSV keeps the raw field values (including the
    packed float bits); this helper only improves the Markdown reports.
    """

    native = to_native(value)
    if field_name == "rgb" and isinstance(native, (int, float)):
        try:
            float_value = float(native)
            if not math.isnan(float_value):
                packed = np.array([float_value], dtype=np.float32).view(np.uint32)[0]
                red = int((packed >> 16) & 0xFF)
                green = int((packed >> 8) & 0xFF)
                blue = int(packed & 0xFF)
                return f"rgb({red},{green},{blue})"
        except (TypeError, ValueError):
            pass
    return format_value(value)


@dataclass
class SourceObservation:
    """One original measurement of a grid cell from one arrived tile."""

    part_id: str
    pcd_index: int
    row: int
    col: int
    values: Dict[str, Any]
    sample_number: Optional[int] = None
    track_id: Optional[str] = None
    candidate_id: Optional[str] = None
    source_path: Optional[str] = None
    nan_fields: Tuple[str, ...] = ()

    def source_label(self) -> str:
        """Traceable provenance label: part, in-file point index and sample number."""

        label = f"部件 {self.part_id} / 档内点号 #{self.pcd_index}"
        if self.sample_number is not None:
            label += f" / 样点号 {self.sample_number}"
        if self.track_id is not None:
            label += f" / 轨次 {self.track_id}"
        if self.candidate_id is not None:
            label += f" / 候选 {self.candidate_id}"
        return label

    def to_dict(self) -> Dict[str, Any]:
        return {
            "part_id": self.part_id,
            "track_id": self.track_id,
            "candidate_id": self.candidate_id,
            "pcd_index": self.pcd_index,
            "sample_number": self.sample_number,
            "row": self.row,
            "col": self.col,
            "values": dict(self.values),
            "nan_fields": list(self.nan_fields),
            "source_path": self.source_path,
        }


@dataclass
class CellRecord:
    """Coverage and verification record for one base-grid cell."""

    row: int
    col: int
    status: CellStatus
    observations: List[SourceObservation] = field(default_factory=list)
    field_consistency: Dict[str, bool] = field(default_factory=dict)
    identity_consistent: bool = True
    consistent: bool = True
    conflict_reasons: List[str] = field(default_factory=list)
    output_values: Dict[str, Any] = field(default_factory=dict)
    filled_from_template: bool = False
    fill_template_id: Optional[str] = None
    notes: List[str] = field(default_factory=list)

    @property
    def source_parts(self) -> List[str]:
        return [observation.part_id for observation in self.observations]

    @property
    def is_conflict(self) -> bool:
        return self.status == CellStatus.CONFLICT

    @property
    def nan_fields(self) -> List[str]:
        fields: List[str] = []
        for observation in self.observations:
            for name in observation.nan_fields:
                if name not in fields:
                    fields.append(name)
        if self.filled_from_template:
            for name, value in self.output_values.items():
                native = to_native(value)
                if isinstance(native, float) and math.isnan(native) and name not in fields:
                    fields.append(name)
        return fields

    def to_dict(self) -> Dict[str, Any]:
        return {
            "row": self.row,
            "col": self.col,
            "status": self.status.value,
            "status_zh": STATUS_ZH[self.status],
            "source_count": len(self.observations),
            "source_parts": self.source_parts,
            "observations": [observation.to_dict() for observation in self.observations],
            "field_consistency": dict(self.field_consistency),
            "identity_consistent": self.identity_consistent,
            "consistent": self.consistent,
            "conflict_reasons": list(self.conflict_reasons),
            "output_values": dict(self.output_values),
            "filled_from_template": self.filled_from_template,
            "fill_template_id": self.fill_template_id,
            "nan_fields": self.nan_fields,
            "notes": list(self.notes),
        }


@dataclass
class PartCoverage:
    """Coverage of one part number (tile archive) against the base grid."""

    part_id: str
    track_id: Optional[str]
    candidate_id: Optional[str]
    row_range: Tuple[int, int]
    col_range: Tuple[int, int]
    range_cells: List[Tuple[int, int]]
    observed_cells: List[Tuple[int, int]]
    shared_cells: List[Tuple[int, int]]
    conflict_cells: List[Tuple[int, int]]
    unobserved_in_range: List[Tuple[int, int]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "part_id": self.part_id,
            "track_id": self.track_id,
            "candidate_id": self.candidate_id,
            "row_range": list(self.row_range),
            "col_range": list(self.col_range),
            "range_cells": [list(cell) for cell in self.range_cells],
            "observed_cells": [list(cell) for cell in self.observed_cells],
            "shared_cells": [list(cell) for cell in self.shared_cells],
            "conflict_cells": [list(cell) for cell in self.conflict_cells],
            "unobserved_in_range": [list(cell) for cell in self.unobserved_in_range],
        }


class CoverageTable:
    """The coverage table: one row per base-grid cell plus per-part queries."""

    def __init__(
        self,
        shape: Tuple[int, int],
        cells: Sequence[CellRecord],
        output_fields: Sequence[str],
        identity_field: Optional[str],
        fill_template_id: Optional[str] = None,
    ) -> None:
        self.rows, self.cols = shape
        self.output_fields = tuple(output_fields)
        self.identity_field = identity_field
        self.fill_template_id = fill_template_id
        self._cells: Dict[Tuple[int, int], CellRecord] = {
            (cell.row, cell.col): cell for cell in cells
        }

    def cell(self, row: int, col: int) -> CellRecord:
        return self._cells[(row, col)]

    def all_cells(self) -> List[CellRecord]:
        """All cell records in original grid row-major order."""

        return [self._cells[(row, col)] for row in range(self.rows) for col in range(self.cols)]

    def cells_with_status(self, status: CellStatus) -> List[CellRecord]:
        return [cell for cell in self.all_cells() if cell.status == status]

    def unread_cells(self) -> List[Tuple[int, int]]:
        """Positions the camera never read (no real observation)."""

        return [(cell.row, cell.col) for cell in self.all_cells() if not cell.observations]

    def repeated_cells(self) -> List[Tuple[int, int]]:
        """Positions that actually received at least two source measurements."""

        return [(cell.row, cell.col) for cell in self.all_cells() if len(cell.observations) >= 2]

    def duplicate_consistent_cells(self) -> List[Tuple[int, int]]:
        return [(cell.row, cell.col) for cell in self.cells_with_status(CellStatus.DUPLICATE)]

    def conflict_cells(self) -> List[CellRecord]:
        return self.cells_with_status(CellStatus.CONFLICT)

    def measured_nan_cells(self) -> List[CellRecord]:
        """Cells carrying a genuinely measured NaN (evidence distinct from fill)."""

        result: List[CellRecord] = []
        for cell in self.all_cells():
            if cell.observations and any(name in cell.nan_fields for name in self.output_fields):
                result.append(cell)
        return result

    def part_ids(self) -> List[str]:
        seen: List[str] = []
        for cell in self.all_cells():
            for observation in cell.observations:
                if observation.part_id not in seen:
                    seen.append(observation.part_id)
        return seen

    def part_coverage(self, part_id: str) -> PartCoverage:
        """Query coverage for one part number.

        Returns the rectangle the part declared, the cells it actually read,
        the cells where it participated in a real overlap, its conflict cells
        and any declared-range cell it failed to provide.
        """

        observed: List[Tuple[int, int]] = []
        shared: List[Tuple[int, int]] = []
        conflicts: List[Tuple[int, int]] = []
        track_id: Optional[str] = None
        candidate_id: Optional[str] = None
        row_range: Optional[Tuple[int, int]] = None
        col_range: Optional[Tuple[int, int]] = None

        for cell in self.all_cells():
            mine = [o for o in cell.observations if o.part_id == part_id]
            if not mine:
                continue
            observed.append((cell.row, cell.col))
            observation = mine[0]
            track_id = observation.track_id
            candidate_id = observation.candidate_id
            if len(cell.observations) >= 2:
                shared.append((cell.row, cell.col))
            if cell.is_conflict:
                conflicts.append((cell.row, cell.col))

        # The declared range is reconstructed from the observations' placement
        # is not enough for a shifted track, so callers normally use
        # ``parts()`` built from Tile metadata; this fallback derives the
        # bounding box of the observed cells.
        if observed:
            rows = [r for r, _ in observed]
            cols = [c for _, c in observed]
            row_range = (min(rows), max(rows) + 1)
            col_range = (min(cols), max(cols) + 1)
        else:
            row_range = (0, 0)
            col_range = (0, 0)

        range_cells = [
            (r, c)
            for r in range(row_range[0], row_range[1])
            for c in range(col_range[0], col_range[1])
        ]
        unobserved = [cell for cell in range_cells if cell not in observed]

        return PartCoverage(
            part_id=part_id,
            track_id=track_id,
            candidate_id=candidate_id,
            row_range=row_range,
            col_range=col_range,
            range_cells=range_cells,
            observed_cells=observed,
            shared_cells=shared,
            conflict_cells=conflicts,
            unobserved_in_range=unobserved,
        )

    def parts(self, tiles: Optional[Sequence["Tile"]] = None) -> Dict[str, PartCoverage]:
        """Per-part coverage, optionally using exact declared tile ranges."""

        coverage_by_part = {part_id: self.part_coverage(part_id) for part_id in self.part_ids()}
        if tiles is None:
            return coverage_by_part

        for tile in tiles:
            part = coverage_by_part.get(tile.part_id)
            if part is None:
                # Tile produced no observations at all (empty cloud) -- still
                # report its declared rectangle.
                part = PartCoverage(
                    part_id=tile.part_id,
                    track_id=tile.track_id,
                    candidate_id=tile.candidate_id,
                    row_range=(tile.row_start, tile.row_end),
                    col_range=(tile.col_start, tile.col_end),
                    range_cells=tile.range_cells,
                    observed_cells=[],
                    shared_cells=[],
                    conflict_cells=[],
                    unobserved_in_range=list(tile.range_cells),
                )
                coverage_by_part[tile.part_id] = part
                continue

            range_cells = list(tile.range_cells)
            observed_set = set(part.observed_cells)
            part.row_range = (tile.row_start, tile.row_end)
            part.col_range = (tile.col_start, tile.col_end)
            part.range_cells = range_cells
            part.track_id = tile.track_id
            part.candidate_id = tile.candidate_id
            part.unobserved_in_range = [cell for cell in range_cells if cell not in observed_set]
        return coverage_by_part

    def to_flat_records(self) -> List[Dict[str, str]]:
        """Flattened one-row-per-cell records for CSV export."""

        records: List[Dict[str, str]] = []
        for cell in self.all_cells():
            nan_fields = sorted(set(cell.nan_fields))
            records.append(
                {
                    "row": str(cell.row),
                    "col": str(cell.col),
                    "status": cell.status.value,
                    "status_zh": STATUS_ZH[cell.status],
                    "source_count": str(len(cell.observations)),
                    "part_ids": ";".join(o.part_id for o in cell.observations),
                    "track_ids": ";".join(
                        dict.fromkeys(o.track_id or "" for o in cell.observations)
                    )
                    .replace(";;", ";")
                    .strip(";"),
                    "candidate_ids": ";".join(
                        dict.fromkeys(o.candidate_id or "" for o in cell.observations)
                    )
                    .replace(";;", ";")
                    .strip(";"),
                    "pcd_indices": ";".join(str(o.pcd_index) for o in cell.observations),
                    "sample_numbers": ";".join(
                        "" if o.sample_number is None else str(o.sample_number)
                        for o in cell.observations
                    ),
                    "field_consistency": ";".join(
                        f"{name}={'1' if ok else '0'}"
                        for name, ok in cell.field_consistency.items()
                    ),
                    "identity_consistent": str(cell.identity_consistent).lower(),
                    "filled_from_template": str(cell.filled_from_template).lower(),
                    "fill_template_id": cell.fill_template_id or "",
                    "nan_fields": ";".join(nan_fields),
                    "output_values_json": json.dumps(
                        cell.output_values, ensure_ascii=False, default=json_default
                    ),
                    "evidence": " | ".join(
                        [o.source_label() for o in cell.observations]
                        + cell.conflict_reasons
                        + cell.notes
                    ),
                }
            )
        return records

    def write_csv(self, path: PathLike) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        records = self.to_flat_records()
        fieldnames = (
            list(records[0].keys())
            if records
            else [
                "row",
                "col",
                "status",
                "status_zh",
                "source_count",
                "part_ids",
                "track_ids",
                "candidate_ids",
                "pcd_indices",
                "sample_numbers",
                "field_consistency",
                "identity_consistent",
                "filled_from_template",
                "fill_template_id",
                "nan_fields",
                "output_values_json",
                "evidence",
            ]
        )
        with path.open("w", encoding="utf-8", newline="") as fp:
            writer = csv.DictWriter(fp, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(records)
        return path

    def to_dict(self, tiles: Optional[Sequence["Tile"]] = None) -> Dict[str, Any]:
        status_counts: Dict[str, int] = {status.value: 0 for status in CellStatus}
        for cell in self.all_cells():
            status_counts[cell.status.value] += 1
        return {
            "grid": {"rows": self.rows, "cols": self.cols, "points": self.rows * self.cols},
            "output_fields": list(self.output_fields),
            "identity_field": self.identity_field,
            "fill_template_id": self.fill_template_id,
            "status_counts": status_counts,
            "unread_cells": [list(cell) for cell in self.unread_cells()],
            "repeated_cells": [list(cell) for cell in self.repeated_cells()],
            "conflict_cells": [cell.to_dict() for cell in self.conflict_cells()],
            "measured_nan_cells": [cell.to_dict() for cell in self.measured_nan_cells()],
            "cells": [cell.to_dict() for cell in self.all_cells()],
            "parts": {part_id: part.to_dict() for part_id, part in self.parts(tiles).items()},
        }

    def write_json(self, path: PathLike, tiles: Optional[Sequence["Tile"]] = None) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fp:
            json.dump(
                self.to_dict(tiles),
                fp,
                ensure_ascii=False,
                indent=2,
                default=json_default,
            )
        return path

    def grid_status_map(self) -> List[List[str]]:
        return [
            [STATUS_MARK[self.cell(row, col).status] for col in range(self.cols)]
            for row in range(self.rows)
        ]

    def render_markdown(self, title: str = "覆盖表") -> str:
        lines: List[str] = [f"## {title}", ""]
        lines.append(
            f"网格 {self.rows} 行 × {self.cols} 列；输出字段 {', '.join(self.output_fields)}。"
        )
        lines.append("")
        lines.append(
            "状态图例：" + "　".join(f"{STATUS_MARK[s]} {STATUS_ZH[s]}" for s in CellStatus)
        )
        lines.append("")
        lines.append(
            "| 行\\列 | " + " | ".join(f"第{c + 1}格(c={c})" for c in range(self.cols)) + " |"
        )
        lines.append("| --- | " + " | ".join("---" for _ in range(self.cols)) + " |")
        for row in range(self.rows):
            marks = [STATUS_MARK[self.cell(row, col).status] for col in range(self.cols)]
            lines.append(f"| 第{row + 1}行(r={row}) | " + " | ".join(marks) + " |")
        lines.append("")

        lines.append("### 逐格证据")
        lines.append("")
        lines.append(
            "| 格 (r,c) | 状态 | 来源（部件 / 档内点号 / 样点号） | 字段一致性 | 模板填充 |"
        )
        lines.append("| --- | --- | --- | --- | --- |")
        for cell in self.all_cells():
            sources = (
                "<br>".join(o.source_label().replace("|", "/") for o in cell.observations) or "—"
            )
            consistency = (
                "、".join(
                    f"{name}:{'一致' if ok else '不一致'}"
                    for name, ok in cell.field_consistency.items()
                )
                or "—"
            )
            if self.identity_field:
                consistency += f"；样点号:{'一致' if cell.identity_consistent else '不一致'}"
            lines.append(
                f"| ({cell.row},{cell.col}) | {STATUS_ZH[cell.status]} | {sources} | "
                f"{consistency} | {'是' if cell.filled_from_template else '否'} |"
            )
        lines.append("")

        lines.append("### 按部件号查询")
        lines.append("")
        lines.append(
            "| 部件号 | 轨次/候选 | 声明行列范围 | 实读格 | 参与实际重复 | 冲突格 | 范围内缺测 |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for part_id, part in self.parts().items():
            track = part.track_id or "—"
            candidate = part.candidate_id or "—"
            rng = (
                f"行[{part.row_range[0]},{part.row_range[1]}) "
                f"列[{part.col_range[0]},{part.col_range[1]})"
            )
            observed = _format_cells(part.observed_cells)
            shared = _format_cells(part.shared_cells)
            conflict_text = _format_cells(part.conflict_cells)
            missing = _format_cells(part.unobserved_in_range)
            lines.append(
                f"| `{part_id}` | {track}/{candidate} | {rng} | "
                f"{observed} | {shared} | {conflict_text} | {missing} |"
            )
        lines.append("")

        unread = self.unread_cells()
        repeated = self.repeated_cells()
        conflicts = self.conflict_cells()
        nan_measured = self.measured_nan_cells()
        lines.append("### 汇总查询")
        lines.append("")
        lines.append(f"- 相机未读到的位置（覆盖表记未拍）：{_format_cells(unread) or '无'}")
        lines.append(f"- 参与实际重复的位置：{_format_cells(repeated) or '无'}")
        lines.append(f"- 冲突位置：{_format_cells([(c.row, c.col) for c in conflicts]) or '无'}")
        lines.append(
            "- 真实采到但字段为 NaN 的位置（与模板填充 NaN 证据不同）："
            f"{_format_cells([(c.row, c.col) for c in nan_measured]) or '无'}"
        )
        lines.append("")
        return "\n".join(lines)


def _format_cells(cells: Sequence[Tuple[int, int]]) -> str:
    if not cells:
        return ""
    return ", ".join(f"({r},{c})" for r, c in cells)


@dataclass
class Tile:
    """One arrived organized PCD tile with its exact base-grid rectangle."""

    part_id: str
    cloud: PointCloud
    row_start: int
    row_end: int
    col_start: int
    col_end: int
    path: Optional[Path] = None
    track_id: Optional[str] = None
    candidate_id: Optional[str] = None

    @classmethod
    def from_pcd(  # noqa: PLR0913 - thin archive loader with explicit placement
        cls,
        part_id: str,
        path: PathLike,
        row_range: Tuple[int, int],
        col_range: Tuple[int, int],
        track_id: Optional[str] = None,
        candidate_id: Optional[str] = None,
    ) -> "Tile":
        row_start, row_end = row_range
        col_start, col_end = col_range
        return cls(
            part_id=part_id,
            cloud=PointCloud.from_path(path),
            row_start=row_start,
            row_end=row_end,
            col_start=col_start,
            col_end=col_end,
            path=Path(path),
            track_id=track_id,
            candidate_id=candidate_id,
        )

    @property
    def height(self) -> int:
        return self.row_end - self.row_start

    @property
    def width(self) -> int:
        return self.col_end - self.col_start

    @property
    def row_range(self) -> Tuple[int, int]:
        return (self.row_start, self.row_end)

    @property
    def col_range(self) -> Tuple[int, int]:
        return (self.col_start, self.col_end)

    @property
    def range_cells(self) -> List[Tuple[int, int]]:
        return [
            (row, col)
            for row in range(self.row_start, self.row_end)
            for col in range(self.col_start, self.col_end)
        ]

    def shifted(
        self,
        drow: int = 0,
        dcol: int = 0,
        candidate_id: Optional[str] = None,
    ) -> "Tile":
        """Return a copy placed by a translation candidate (track alignment)."""

        return replace(
            self,
            row_start=self.row_start + drow,
            row_end=self.row_end + drow,
            col_start=self.col_start + dcol,
            col_end=self.col_end + dcol,
            candidate_id=candidate_id if candidate_id is not None else self.candidate_id,
        )


@dataclass
class FillTemplate:
    """The small fill template shipped with the archive bundle."""

    template_id: str
    values: Dict[str, Any]
    path: Optional[Path] = None

    @classmethod
    def from_pcd(cls, path: PathLike, template_id: str = "bundle-fill-template") -> "FillTemplate":
        template_path = Path(path)
        pc = PointCloud.from_path(template_path)
        if pc.points < 1:
            raise TileMosaicError(
                f"Fill template {template_path} has no point to read fill values from"
            )
        values = {name: to_native(pc.pc_data[name][0]) for name in pc.metadata.fields}
        return cls(template_id=template_id, values=values, path=template_path)


@dataclass
class MergeConfig:
    """Knobs for :func:`merge_tiles`."""

    identity_field: str = IDENTITY_FIELD_DEFAULT
    output_fields: Optional[Sequence[str]] = None
    raise_on_conflict: bool = False


@dataclass
class MosaicResult:
    """Outcome of merging tiles into one grid plus its coverage table."""

    shape: Tuple[int, int]
    cloud: Optional[PointCloud]
    coverage: CoverageTable
    conflicts: List[CellRecord]
    fill_template_id: Optional[str] = None
    label: Optional[str] = None

    @property
    def ok(self) -> bool:
        """True only when no conflict blocked the official grid PCD."""

        return self.cloud is not None and not self.conflicts

    def require_cloud(self) -> PointCloud:
        if self.cloud is None:
            raise MosaicConflictError(self.conflicts)
        return self.cloud

    def save_cloud(self, path: PathLike, encoding: Encoding = Encoding.BINARY) -> Path:
        """Save the official grid PCD.

        Defaults to binary so bit-packed ``rgb`` fields and exact NaN bit
        patterns survive the round trip; pass ``Encoding.ASCII`` for an
        inspectable text archive (note fixed-point ASCII formatting cannot
        preserve bit-packed RGB).
        """

        cloud = self.require_cloud()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        cloud.save(path, encoding=encoding)
        return path

    def write_coverage(self, out_dir: PathLike, stem: str = "coverage") -> Tuple[Path, Path]:
        out_dir = Path(out_dir)
        csv_path = self.coverage.write_csv(out_dir / f"{stem}.csv")
        json_path = self.coverage.write_json(out_dir / f"{stem}.json")
        return csv_path, json_path

    def render_report(self, title: str = "瓦片合并报告") -> str:
        return render_mosaic_report(self, title=title)

    def write_report(self, path: PathLike, title: str = "瓦片合并报告") -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render_report(title), encoding="utf-8")
        return path


@dataclass
class TileBundle:
    """A manifest-driven archive bundle: grid shape, tiles and fill template."""

    shape: Tuple[int, int]
    tiles: List[Tile]
    fill_template: Optional[FillTemplate]
    manifest_path: Optional[Path] = None
    identity_field: str = IDENTITY_FIELD_DEFAULT

    @classmethod
    def load(cls, manifest_path: PathLike) -> "TileBundle":
        manifest_path = Path(manifest_path)
        with manifest_path.open("r", encoding="utf-8") as fp:
            manifest = json.load(fp)
        base_dir = manifest_path.parent
        grid = manifest["grid"]
        shape = (int(grid["rows"]), int(grid["cols"]))
        identity_field = str(manifest.get("identity_field", IDENTITY_FIELD_DEFAULT))

        fill_template: Optional[FillTemplate] = None
        if manifest.get("fill_template"):
            fill_template = FillTemplate.from_pcd(base_dir / manifest["fill_template"])

        tiles: List[Tile] = []
        for item in manifest["tiles"]:
            tiles.append(
                Tile.from_pcd(
                    part_id=str(item["part_id"]),
                    path=base_dir / str(item["file"]),
                    row_range=(int(item["row_range"][0]), int(item["row_range"][1])),
                    col_range=(int(item["col_range"][0]), int(item["col_range"][1])),
                    track_id=item.get("track_id"),
                    candidate_id=item.get("candidate_id"),
                )
            )
        return cls(
            shape=shape,
            tiles=tiles,
            fill_template=fill_template,
            manifest_path=manifest_path,
            identity_field=identity_field,
        )

    def merge(self, config: Optional[MergeConfig] = None) -> MosaicResult:
        cfg = config or MergeConfig(identity_field=self.identity_field)
        return merge_tiles(
            self.tiles,
            self.shape,
            fill_template=self.fill_template,
            config=cfg,
        )


def _check_schema_consistency(tiles: Sequence[Tile]) -> Tuple[str, ...]:
    reference = tiles[0].cloud.metadata
    reference_schema = (reference.fields, reference.type, reference.size, reference.count)
    for tile in tiles[1:]:
        metadata = tile.cloud.metadata
        schema = (metadata.fields, metadata.type, metadata.size, metadata.count)
        if schema != reference_schema:
            raise TileSchemaError(
                f"Tiles {tiles[0].part_id} and {tile.part_id} have inconsistent "
                f"fields/types: {reference.fields}/{reference.type} vs "
                f"{metadata.fields}/{metadata.type}"
            )
    return tuple(reference.fields)


def _place_tile(
    tile: Tile,
    grid: Dict[Tuple[int, int], List[SourceObservation]],
    shape: Tuple[int, int],
    identity_field: Optional[str],
) -> None:
    nrows, ncols = shape
    if tile.row_start < 0 or tile.col_start < 0:
        raise TileMosaicError(f"Tile {tile.part_id} has negative range origin")
    if tile.row_end > nrows or tile.col_end > ncols:
        raise TileMosaicError(
            f"Tile {tile.part_id} range rows[{tile.row_start},{tile.row_end}) "
            f"cols[{tile.col_start},{tile.col_end}) outside grid {nrows}x{ncols}"
        )
    expected_points = tile.height * tile.width
    data_length = len(tile.cloud.pc_data)
    if data_length != expected_points:
        raise TileSchemaError(
            f"Tile {tile.part_id} declares {tile.height}x{tile.width}={expected_points} "
            f"grid cells but its PCD data has {data_length} points"
        )

    field_names = tile.cloud.pc_data.dtype.names or ()
    for pcd_index in range(data_length):
        local_row, local_col = divmod(pcd_index, tile.width)
        row = tile.row_start + local_row
        col = tile.col_start + local_col
        values = {name: to_native(tile.cloud.pc_data[name][pcd_index]) for name in field_names}
        sample_number: Optional[int] = None
        if identity_field is not None and identity_field in values:
            raw_sample = values[identity_field]
            sample_number = int(raw_sample) if raw_sample is not None else None
        nan_fields = tuple(
            name for name, value in values.items() if isinstance(value, float) and math.isnan(value)
        )
        grid[(row, col)].append(
            SourceObservation(
                part_id=tile.part_id,
                pcd_index=pcd_index,
                row=row,
                col=col,
                values=values,
                sample_number=sample_number,
                track_id=tile.track_id,
                candidate_id=tile.candidate_id,
                source_path=str(tile.path) if tile.path is not None else None,
                nan_fields=nan_fields,
            )
        )


def _default_fill_for(dtype: np.dtype) -> Union[float, int, None]:
    if np.issubdtype(dtype, np.floating):
        return float("nan")
    if np.issubdtype(dtype, np.integer):
        return 0
    return None


def _build_cell_record(  # noqa: PLR0913, PLR0912 - per-cell verification rules
    row: int,
    col: int,
    observations: List[SourceObservation],
    output_fields: Sequence[str],
    identity_field: Optional[str],
    fill_values: Mapping[str, Any],
    fill_template: Optional[FillTemplate],
) -> CellRecord:
    record = CellRecord(row=row, col=col, status=CellStatus.MEASURED)
    record.observations = observations

    if not observations:
        record.status = CellStatus.NOT_SHOT_FILLED if fill_values else CellStatus.EMPTY
        record.filled_from_template = bool(fill_values)
        record.fill_template_id = fill_template.template_id if fill_template else None
        record.output_values = {}
        for name in output_fields:
            if name in fill_values:
                record.output_values[name] = fill_values[name]
            else:
                record.output_values[name] = float("nan")
                record.notes.append(f"填充模板未提供字段 {name}，使用 NaN 兜底")
        if fill_values:
            record.notes.append("该格未被相机读到，PCD 中写入随档模板填充值，覆盖表记未拍")
        return record

    consistency: Dict[str, bool] = {}
    for name in output_fields:
        field_values = [observation.values.get(name) for observation in observations]
        consistent = all(
            values_equal_nan_aware(field_values[0], candidate) for candidate in field_values[1:]
        )
        consistency[name] = consistent
    record.field_consistency = consistency

    if identity_field is not None:
        sample_numbers = [
            observation.sample_number
            for observation in observations
            if observation.sample_number is not None
        ]
        record.identity_consistent = len(set(sample_numbers)) <= 1 and (
            len(sample_numbers) == len(observations)
        )
    else:
        record.identity_consistent = True

    field_all_consistent = all(consistency.values())

    if len(observations) == 1:
        record.status = CellStatus.MEASURED
    elif field_all_consistent and record.identity_consistent:
        record.status = CellStatus.DUPLICATE
        record.notes.append("同一物理样点的实际重复；坐标重开一份，来源登记多份")
    else:
        record.status = CellStatus.CONFLICT
        record.consistent = False
        if not record.identity_consistent:
            ids = [
                f"{observation.part_id}#{observation.pcd_index}="
                f"{observation.sample_number if observation.sample_number is not None else '?'}"
                for observation in observations
            ]
            record.conflict_reasons.append("重叠点样点号不同：" + "；".join(ids))
        for name, ok in consistency.items():
            if not ok:
                rendered = [
                    f"{o.part_id}={display_field_value(name, o.values.get(name))}"
                    for o in observations
                ]
                record.conflict_reasons.append(
                    f"字段 {name} 取值不一致（NaN 与 NaN 视为相等）：" + "；".join(rendered)
                )
        record.notes.append("冲突格不挑选任何一次原测，需先按报告核验两次原测")
        return record

    record.consistent = True
    record.output_values = {name: observations[0].values.get(name) for name in output_fields}
    nan_fields = record.nan_fields
    if nan_fields:
        record.notes.append(
            f"真实采到的 NaN 字段 {', '.join(nan_fields)} 保留原测证据，与未拍格的模板填充 NaN 区分"
        )
    return record


def _build_organized_cloud(
    shape: Tuple[int, int],
    output_fields: Sequence[str],
    reference_cloud: PointCloud,
    cells: Sequence[CellRecord],
) -> PointCloud:
    nrows, ncols = shape
    arrays: List[np.ndarray] = []
    types: List[np.dtype[Any]] = []
    reference_data = reference_cloud.pc_data
    for name in output_fields:
        dtype = reference_data.dtype[name]
        column = np.array(
            [cell.output_values.get(name, _default_fill_for(dtype)) for cell in cells],
            dtype=dtype,
        )
        arrays.append(column)
        types.append(dtype)

    cloud = PointCloud.from_points(arrays, list(output_fields), types)
    cloud.metadata = cloud.metadata.derive(
        points=nrows * ncols,
        width=ncols,
        height=nrows,
        data=Encoding.BINARY_COMPRESSED,
        viewpoint=reference_cloud.metadata.viewpoint,
    )
    return cloud


def merge_tiles(  # noqa: PLR0912 - staged validation, placement and verification
    tiles: Sequence[Tile],
    shape: Tuple[int, int],
    fill_template: Optional[FillTemplate] = None,
    fill_values: Optional[Mapping[str, Any]] = None,
    config: Optional[MergeConfig] = None,
) -> MosaicResult:
    """Merge arrived tiles into one organized 2D-grid :class:`PointCloud`.

    Args:
        tiles: Arrived tiles with exact base-grid ranges.  Order does not
            matter; placement is driven by the declared ranges.
        shape: ``(rows, cols)`` of the original base image.
        fill_template: Bundled small template whose values fill unphotographed
            cells (the sample template is all-NaN).
        fill_values: Optional explicit fill mapping merged on top of the
            template values.
        config: Identity-field and output-field options.

    Returns:
        MosaicResult with the organized cloud (``None`` when blocking
        conflicts exist), the coverage table and the conflict records.
    """

    cfg = config or MergeConfig()
    if not tiles:
        raise TileMosaicError("merge_tiles requires at least one tile")
    nrows, ncols = shape
    if nrows <= 0 or ncols <= 0:
        raise TileMosaicError(f"grid shape must be positive, got {shape}")

    schema_fields = _check_schema_consistency(tiles)
    identity_field = (
        cfg.identity_field
        if cfg.identity_field in schema_fields
        and cfg.identity_field in (tiles[0].cloud.pc_data.dtype.names or ())
        else None
    )
    if cfg.output_fields is not None:
        missing = [name for name in cfg.output_fields if name not in schema_fields]
        if missing:
            raise TileMosaicError(f"output fields not present in tiles: {missing}")
        output_fields = tuple(cfg.output_fields)
    else:
        output_fields = tuple(name for name in schema_fields if name != identity_field)

    resolved_fill: Dict[str, Any] = {}
    if fill_template is not None:
        resolved_fill.update(fill_template.values)
    if fill_values is not None:
        resolved_fill.update(dict(fill_values))
    # Only keep fill values for fields that actually go into the grid PCD.
    resolved_fill = {name: value for name, value in resolved_fill.items() if name in output_fields}

    grid: Dict[Tuple[int, int], List[SourceObservation]] = {
        (row, col): [] for row in range(nrows) for col in range(ncols)
    }
    for tile in tiles:
        _place_tile(tile, grid, shape, identity_field)

    cells: List[CellRecord] = []
    conflicts: List[CellRecord] = []
    for row in range(nrows):
        for col in range(ncols):
            record = _build_cell_record(
                row,
                col,
                grid[(row, col)],
                output_fields,
                identity_field,
                resolved_fill,
                fill_template,
            )
            cells.append(record)
            if record.is_conflict:
                conflicts.append(record)

    coverage = CoverageTable(
        shape=shape,
        cells=cells,
        output_fields=output_fields,
        identity_field=identity_field,
        fill_template_id=fill_template.template_id if fill_template else None,
    )

    cloud: Optional[PointCloud] = None
    if not conflicts:
        cloud = _build_organized_cloud(shape, output_fields, tiles[0].cloud, cells)

    result = MosaicResult(
        shape=shape,
        cloud=cloud,
        coverage=coverage,
        conflicts=conflicts,
        fill_template_id=fill_template.template_id if fill_template else None,
    )

    if cfg.raise_on_conflict and conflicts:
        raise MosaicConflictError(conflicts)
    return result


def render_conflict_details(conflicts: Sequence[CellRecord]) -> str:
    lines: List[str] = ["### 冲突格的两次（及多次）原测", ""]
    for cell in conflicts:
        lines.append(f"#### 格 ({cell.row},{cell.col})")
        lines.append("")
        for reason in cell.conflict_reasons:
            lines.append(f"- {reason}")
        lines.append("")
        if cell.observations:
            field_names = list(cell.observations[0].values.keys())
            header = "| 来源 | 档内点号 | 样点号 | " + " | ".join(field_names) + " |"
            separator = "| --- | --- | --- | " + " | ".join("---" for _ in field_names) + " |"
            lines.extend([header, separator])
            for observation in cell.observations:
                sample_label = (
                    observation.sample_number if observation.sample_number is not None else "—"
                )
                row_values = [
                    display_field_value(name, observation.values.get(name)) for name in field_names
                ]
                lines.append(
                    f"| `{observation.part_id}` | {observation.pcd_index} | "
                    f"{sample_label} | " + " | ".join(row_values) + " |"
                )
            lines.append("")
        lines.append("> 处理规则：不挑选前一次原测凑完整图；需按部件追索并核验后再决定对齐。")
        lines.append("")
    return "\n".join(lines)


def render_mosaic_report(result: MosaicResult, title: str = "瓦片合并报告") -> str:
    lines: List[str] = [f"# {title}", ""]
    if result.ok:
        lines.append(
            f"**结论：全卷合并一致，已产出二维网格正式 PCD**"
            f"（{result.shape[0]} 行 × {result.shape[1]} 列，"
            f"POINTS={result.shape[0] * result.shape[1]}，WIDTH={result.shape[1]}，"
            f"HEIGHT={result.shape[0]}）。"
        )
    else:
        lines.append(
            f"**结论：发现 {len(result.conflicts)} 个重叠冲突格，未产出正式 PCD**；"
            "以下先逐格报告全部原测，不得挑前一次凑图。"
        )
    if result.label:
        lines.append(f"对齐选择：`{result.label}`")
    lines.append("")
    lines.append(result.coverage.render_markdown("覆盖表（Coverage Table）"))
    if result.conflicts:
        lines.append(render_conflict_details(result.conflicts))
    lines.append(
        "说明：未拍格只写入随档小模板的填充值（本样例为 NaN），覆盖表状态为"
        " `not_shot_filled`；真实采到的 NaN 格状态为 `measured`/`duplicate`，"
        "两者证据分开保存。原有 `PointCloud + PointCloud` / `PointCloud.from_list` "
        "不组织合并习惯保持不变。"
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Rescan tracks and translation-candidate alignment
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TranslationCandidate:
    """One shared translation candidate for a whole rescan track."""

    candidate_id: str
    drow: int = 0
    dcol: int = 0
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "drow": self.drow,
            "dcol": self.dcol,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TranslationCandidate":
        return cls(
            candidate_id=str(data["candidate_id"]),
            drow=int(data.get("drow", 0)),
            dcol=int(data.get("dcol", 0)),
            description=str(data.get("description", "")),
        )


@dataclass
class TrackHandover:
    """Handover entry for one track: a shared set of translation candidates."""

    track_id: str
    candidates: Tuple[TranslationCandidate, ...]
    signed: bool = False

    def candidate(self, candidate_id: str) -> TranslationCandidate:
        for candidate in self.candidates:
            if candidate.candidate_id == candidate_id:
                return candidate
        raise TileMosaicError(f"Track {self.track_id} has no candidate {candidate_id}")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "track_id": self.track_id,
            "signed": self.signed,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TrackHandover":
        return cls(
            track_id=str(data["track_id"]),
            candidates=tuple(
                TranslationCandidate.from_dict(item) for item in data.get("candidates", [])
            ),
            signed=bool(data.get("signed", False)),
        )


class HandoverSheet:
    """The handover sheet giving each rescan track its shared candidate numbers."""

    def __init__(self, tracks: Sequence[TrackHandover]) -> None:
        self.tracks: Dict[str, TrackHandover] = {track.track_id: track for track in tracks}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "HandoverSheet":
        return cls([TrackHandover.from_dict(item) for item in data.get("tracks", [])])

    @classmethod
    def from_json(cls, path: PathLike) -> "HandoverSheet":
        with Path(path).open("r", encoding="utf-8") as fp:
            return cls.from_dict(json.load(fp))

    def write_json(self, path: PathLike) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"tracks": [track.to_dict() for track in self.tracks.values()]}
        with path.open("w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
        return path

    def track(self, track_id: str) -> TrackHandover:
        if track_id not in self.tracks:
            raise TileMosaicError(f"Handover sheet has no entry for track {track_id}")
        return self.tracks[track_id]

    def to_dict(self) -> Dict[str, Any]:
        return {"tracks": [track.to_dict() for track in self.tracks.values()]}


@dataclass
class Assignment:
    """One enumerated candidate combination and its merged result."""

    index: int
    choices: Dict[str, str]
    offsets: Dict[str, Tuple[int, int]]
    tiles: List[Tile]
    result: MosaicResult

    @property
    def label(self) -> str:
        return (
            ", ".join(f"{track}={candidate}" for track, candidate in self.choices.items())
            or "fixed"
        )

    @property
    def feasible(self) -> bool:
        return self.result.ok

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "label": self.label,
            "choices": dict(self.choices),
            "offsets": {track: list(offset) for track, offset in self.offsets.items()},
            "feasible": self.feasible,
            "conflict_cells": [cell.to_dict() for cell in self.result.conflicts],
            "coverage": self.result.coverage.to_dict(self.tiles),
        }


@dataclass
class AlignmentReport:
    """All candidate assignments plus the multi-solution per-cell report."""

    shape: Tuple[int, int]
    handover: HandoverSheet
    assignments: List[Assignment]

    def feasible_assignments(self) -> List[Assignment]:
        return [assignment for assignment in self.assignments if assignment.feasible]

    def infeasible_assignments(self) -> List[Assignment]:
        return [assignment for assignment in self.assignments if not assignment.feasible]

    def unique_feasible(self) -> Optional[Assignment]:
        feasible = self.feasible_assignments()
        return feasible[0] if len(feasible) == 1 else None

    def conclusion(self) -> str:
        count = len(self.feasible_assignments())
        if count == 1:
            return "unique"
        if count > 1:
            return "multiple"
        return "none"

    def cell_views(self) -> List[Dict[str, Any]]:
        """Per-cell status/source/consistency across every candidate assignment."""

        nrows, ncols = self.shape
        views: List[Dict[str, Any]] = []
        for row in range(nrows):
            for col in range(ncols):
                per_assignment: List[Dict[str, Any]] = []
                source_signatures = set()
                value_signatures = set()
                for assignment in self.assignments:
                    record = assignment.result.coverage.cell(row, col)
                    sources = [observation.to_dict() for observation in record.observations]
                    per_assignment.append(
                        {
                            "assignment_index": assignment.index,
                            "label": assignment.label,
                            "feasible": assignment.feasible,
                            "status": record.status.value,
                            "status_zh": STATUS_ZH[record.status],
                            "sources": sources,
                            "field_consistency": dict(record.field_consistency),
                            "identity_consistent": record.identity_consistent,
                            "output_values": dict(record.output_values),
                            "filled_from_template": record.filled_from_template,
                            "conflict_reasons": list(record.conflict_reasons),
                        }
                    )
                    if assignment.feasible:
                        source_signatures.add(
                            json.dumps(
                                [
                                    (source["part_id"], source["sample_number"])
                                    for source in sources
                                ],
                                sort_keys=True,
                                default=json_default,
                            )
                        )
                        value_signatures.add(
                            json.dumps(
                                record.output_values,
                                sort_keys=True,
                                default=json_default,
                            )
                        )
                views.append(
                    {
                        "row": row,
                        "col": col,
                        "per_assignment": per_assignment,
                        "candidate_dependent_sources": len(source_signatures) > 1,
                        "candidate_dependent_values": len(value_signatures) > 1,
                    }
                )
        return views

    def to_dict(self) -> Dict[str, Any]:
        return {
            "grid": {"rows": self.shape[0], "cols": self.shape[1]},
            "handover": self.handover.to_dict(),
            "assignment_count": len(self.assignments),
            "feasible_count": len(self.feasible_assignments()),
            "conclusion": self.conclusion(),
            "assignments": [assignment.to_dict() for assignment in self.assignments],
            "cell_views": self.cell_views(),
        }

    def write_json(self, path: PathLike) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fp:
            json.dump(self.to_dict(), fp, ensure_ascii=False, indent=2, default=json_default)
        return path

    def render_markdown(self, title: str = "重扫轨次平移候选对齐报告") -> str:
        return render_alignment_markdown(self, title=title)

    def write_markdown(self, path: PathLike, title: str = "重扫轨次平移候选对齐报告") -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render_markdown(title), encoding="utf-8")
        return path

    def publish_official(
        self,
        choice: Optional[Mapping[str, str]] = None,
    ) -> MosaicResult:
        """Return the official mosaic only after a globally joint alignment.

        With ``choice=None`` this succeeds only when exactly one candidate
        combination is feasible.  Otherwise the operator must supply the
        signed handover choice (track_id -> candidate_id); the chosen
        assignment must be feasible.
        """

        feasible = self.feasible_assignments()
        if choice is None:
            if len(feasible) == 1:
                return feasible[0].result
            raise AlignmentNotUniqueError(len(feasible))

        wanted = dict(choice)
        for assignment in self.assignments:
            if dict(assignment.choices) == wanted:
                if not assignment.feasible:
                    raise MosaicConflictError(assignment.result.conflicts)
                return assignment.result
        raise TileMosaicError(f"No enumerated assignment matches signed choice {wanted}")


def resolve_alignments(  # noqa: PLR0913 - candidate enumeration entry point
    tiles: Sequence[Tile],
    shape: Tuple[int, int],
    handover: HandoverSheet,
    fill_template: Optional[FillTemplate] = None,
    fill_values: Optional[Mapping[str, Any]] = None,
    config: Optional[MergeConfig] = None,
) -> AlignmentReport:
    """Enumerate shared translation candidates and verify every combination.

    All tiles of one track receive the same candidate in a given assignment.
    Signed tracks (``signed=True``) and untracked tiles keep their absolute
    declared ranges and are not enumerated.
    """

    cfg = config or MergeConfig()
    tracked_ids = sorted({tile.track_id for tile in tiles if tile.track_id})
    variable_tracks: List[str] = []
    for track_id in tracked_ids:
        handover_track = handover.track(track_id)
        if handover_track.signed:
            continue
        if not handover_track.candidates:
            raise TileMosaicError(f"Track {track_id} has no translation candidates")
        variable_tracks.append(track_id)

    candidate_options: List[Tuple[TranslationCandidate, ...]] = [
        handover.track(track_id).candidates for track_id in variable_tracks
    ]

    assignments: List[Assignment] = []
    for index, combo in enumerate(product(*candidate_options)):
        choices = {
            track_id: candidate.candidate_id for track_id, candidate in zip(variable_tracks, combo)
        }
        offsets = {
            track_id: (candidate.drow, candidate.dcol)
            for track_id, candidate in zip(variable_tracks, combo)
        }
        effective_tiles: List[Tile] = []
        for tile in tiles:
            if tile.track_id is not None and tile.track_id in offsets:
                drow, dcol = offsets[tile.track_id]
                effective_tiles.append(
                    tile.shifted(
                        drow=drow,
                        dcol=dcol,
                        candidate_id=choices[tile.track_id],
                    )
                )
            else:
                effective_tiles.append(tile)

        result = merge_tiles(
            effective_tiles,
            shape,
            fill_template=fill_template,
            fill_values=fill_values,
            config=cfg,
        )
        assignments.append(
            Assignment(
                index=index,
                choices=choices,
                offsets=offsets,
                tiles=effective_tiles,
                result=result,
            )
        )

    return AlignmentReport(shape=shape, handover=handover, assignments=assignments)


def render_alignment_markdown(  # noqa: PLR0912, PLR0915 - structured multi-solution report
    report: AlignmentReport, title: str
) -> str:
    lines: List[str] = [f"# {title}", ""]
    lines.append(f"样例网格：{report.shape[0]} 行 × {report.shape[1]} 格（一行三格）。")
    lines.append("")

    lines.append("## 交接单：轨次共用平移候选编号")
    lines.append("")
    lines.append("| 轨次 | 签认状态 | 候选编号（平移 drow,dcol / 说明） |")
    lines.append("| --- | --- | --- |")
    for track in report.handover.tracks.values():
        candidates = "<br>".join(
            f"`{candidate.candidate_id}` ({candidate.drow},{candidate.dcol})"
            + (f" {candidate.description}" if candidate.description else "")
            for candidate in track.candidates
        )
        lines.append(
            f"| `{track.track_id}` | {'已签·位置唯一' if track.signed else '重扫·候选待定'} | "
            f"{candidates} |"
        )
    lines.append("")

    lines.append("## 候选组合枚举与可行性")
    lines.append("")
    lines.append(
        "判定规则：同轨所有瓦片共用同一候选；只对真实实拍格做样点号与字段核验，"
        "未拍格不产生约束；真实实拍的 NaN 仍参与样点号核验；字段比较 NaN 与 NaN 相等。"
    )
    lines.append("")
    lines.append("| # | 组合（轨次=候选） | 可行 | 冲突格 |")
    lines.append("| --- | --- | --- | --- |")
    for assignment in report.assignments:
        conflict_cells = _format_cells(
            [(cell.row, cell.col) for cell in assignment.result.conflicts]
        )
        lines.append(
            f"| {assignment.index} | {assignment.label} | "
            f"{'是' if assignment.feasible else '否'} | {conflict_cells or '—'} |"
        )
    lines.append("")

    conclusion_zh = {
        "unique": "唯一可行，可产出正式 PCD",
        "multiple": "多解，需逐格报告并等待签认",
        "none": "无可行组合",
    }
    lines.append(
        f"**全卷对齐结论：{conclusion_zh[report.conclusion()]}**"
        f"（可行组合 {len(report.feasible_assignments())} / {len(report.assignments)}）。"
    )
    lines.append("")

    lines.append("## 多解逐格报告")
    lines.append("")
    for view in report.cell_views():
        row, col = view["row"], view["col"]
        lines.append(f"### 格 第{col + 1}格 (r={row},c={col})")
        lines.append("")
        source_dependent = "是" if view["candidate_dependent_sources"] else "否"
        value_dependent = "是" if view["candidate_dependent_values"] else "否"
        lines.append(
            f"- 候选依赖：来源集合随候选变化 = **{source_dependent}**；"
            f"字段取值随候选变化 = **{value_dependent}**"
        )
        lines.append("")
        lines.append(
            "| 组合 | 实拍状态 | 实际来源集合（部件/轨次/候选/档内点号/样点号） | "
            "字段一致性（NaN=NaN） | 样点号一致 |"
        )
        lines.append("| --- | --- | --- | --- | --- |")
        for item in view["per_assignment"]:
            if item["sources"]:
                source_text = "<br>".join(
                    f"`{s['part_id']}`(轨{s['track_id']}/候{s['candidate_id']}/"
                    f"档#{s['pcd_index']}/样点号{s['sample_number']})"
                    for s in item["sources"]
                )
            else:
                source_text = "无实拍（未拍格，不产生约束）"
            consistency = (
                "、".join(
                    f"{name}:{'一致' if ok else '不一致'}"
                    for name, ok in item["field_consistency"].items()
                )
                or "—"
            )
            lines.append(
                f"| #{item['assignment_index']} {item['label']} | {item['status_zh']} | "
                f"{source_text} | {consistency} | "
                f"{'是' if item['identity_consistent'] else '否'} |"
            )
            for reason in item["conflict_reasons"]:
                lines.append(f"| ↳ 冲突证据 | {reason} | | | |")
        lines.append("")

        # Trace differences by original part across feasible solutions.
        feasible_items = [
            item for item in view["per_assignment"] if item["feasible"] and item["sources"]
        ]
        if len(feasible_items) >= 2:
            lines.append("按原部件追索差异：")
            for item in feasible_items:
                for source in item["sources"]:
                    values_text = ", ".join(
                        f"{name}={display_field_value(name, value)}"
                        for name, value in source["values"].items()
                    )
                    lines.append(
                        f"- 组合 #{item['assignment_index']}（{item['label']}）："
                        f"部件 `{source['part_id']}` 原测 {values_text}"
                    )
            lines.append("")

    lines.append("## 冲突原测明细")
    lines.append("")
    any_conflict = False
    for assignment in report.infeasible_assignments():
        if assignment.result.conflicts:
            any_conflict = True
            lines.append(f"### 组合 #{assignment.index}：{assignment.label}")
            lines.append("")
            lines.append(render_conflict_details(assignment.result.conflicts))
    if not any_conflict:
        lines.append("无冲突组合。")
        lines.append("")

    lines.append(
        "出图门控：只有全卷存在唯一共同对齐、或交接单签认了某一可行候选组合后，"
        "才调用 `AlignmentReport.publish_official()` 产出正式二维网格 PCD 与覆盖表；"
        "多解状态下只产出本报告与标注为草稿的候选 PCD，不冒充正式成果。"
    )
    lines.append("")
    return "\n".join(lines)
