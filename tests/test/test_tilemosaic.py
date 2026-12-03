# ruff: noqa: ANN001, ANN201

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from pypcd4 import Encoding, PointCloud
from pypcd4.tilemosaic import (
    AlignmentNotUniqueError,
    CellStatus,
    FillTemplate,
    HandoverSheet,
    MergeConfig,
    MosaicConflictError,
    Tile,
    TileBundle,
    TileMosaicError,
    TileSchemaError,
    TrackHandover,
    TranslationCandidate,
    merge_tiles,
    resolve_alignments,
    values_equal_nan_aware,
)

WORKSPACE = Path(__file__).resolve().parents[2]
DEMO_SCRIPT = WORKSPACE / "examples" / "gsb59428_tile_merge_demo.py"

GRID_FIELDS = ("x", "y", "z", "intensity", "rgb", "point_id")
FIELD_DTYPE = {
    "x": np.float32,
    "y": np.float32,
    "z": np.float32,
    "intensity": np.float32,
    "rgb": np.float32,
    "point_id": np.uint32,
}
MEASUREMENT_FIELDS = ("x", "y", "z", "intensity", "rgb")


def pack_rgb(colors):
    return PointCloud.encode_rgb(np.asarray(colors, dtype=np.uint8))


def make_cloud(width, height, columns, fields=GRID_FIELDS):
    arrays = [np.asarray(columns[name], dtype=FIELD_DTYPE.get(name, np.float32)) for name in fields]
    types = [FIELD_DTYPE.get(name, np.float32) for name in fields]
    cloud = PointCloud.from_points(arrays, fields, types)
    cloud.metadata = cloud.metadata.derive(width=width, height=height, points=width * height)
    return cloud


def cell_rgb(row, col):
    return (
        min(255, 10 + 200 * row + 10 * col),
        min(255, 30 + 30 * col),
        min(255, 60 + 80 * row + 20 * col),
    )


def cell_columns(cells, overrides=None):
    overrides = overrides or {}
    columns = {}
    for name in ("x", "y", "z", "intensity", "point_id"):
        values = []
        for row, col in cells:
            if name == "x":
                values.append(float(col))
            elif name == "y":
                values.append(float(row))
            elif name == "z":
                values.append(round(0.5 + 0.1 * row + 0.05 * col, 3))
            elif name == "intensity":
                values.append(float(row * 10 + col + 0.25))
            elif name == "point_id":
                values.append(row * 4 + col)
        columns[name] = np.array(values, dtype=FIELD_DTYPE[name])
    columns["rgb"] = pack_rgb([cell_rgb(row, col) for row, col in cells])
    for name, values in overrides.items():
        columns[name] = np.asarray(values, dtype=FIELD_DTYPE.get(name, np.float32))
    return columns


def build_scenario_a_tiles(overlap_b_pid=1, overlap_b_z=None):
    a_cells = [(0, 0), (0, 1), (1, 0), (1, 1)]
    a_columns = cell_columns(a_cells)
    a_columns["intensity"][2] = np.float32(np.nan)  # real measured NaN at (1,0)
    cloud_a = make_cloud(2, 2, a_columns)
    tile_a = Tile("P-A-LEFT2", cloud_a, 0, 2, 0, 2)

    b_cells = [(0, 1), (0, 2), (0, 3)]
    b_columns = cell_columns(b_cells)
    b_columns["point_id"][0] = np.uint32(overlap_b_pid)
    if overlap_b_z is not None:
        b_columns["z"][0] = np.float32(overlap_b_z)
    cloud_b = make_cloud(3, 1, b_columns)
    tile_b = Tile("P-B-TOP234", cloud_b, 0, 1, 1, 4)
    return tile_a, tile_b


def nan_template(fields=MEASUREMENT_FIELDS):
    return FillTemplate(
        "template-nan",
        {name: float("nan") for name in fields},
    )


def test_nan_aware_equality_treats_nan_as_equal():
    assert values_equal_nan_aware(float("nan"), float("nan"))
    assert values_equal_nan_aware(np.float32("nan"), np.float64("nan"))
    assert not values_equal_nan_aware(float("nan"), 1.0)
    assert values_equal_nan_aware(1.25, np.float32(1.25))
    assert not values_equal_nan_aware(1.0, 1.0001)
    assert values_equal_nan_aware(7, np.uint32(7))


def test_scenario_a_reconstructs_grid_with_coverage():
    tile_a, tile_b = build_scenario_a_tiles()
    result = merge_tiles([tile_a, tile_b], (2, 4), fill_template=nan_template())

    assert result.ok
    assert result.cloud is not None
    cloud = result.cloud
    assert cloud.metadata.width == 4
    assert cloud.metadata.height == 2
    assert cloud.metadata.points == 8

    coverage = result.coverage
    statuses = {(cell.row, cell.col): cell.status for cell in coverage.all_cells()}
    assert statuses[(0, 0)] == CellStatus.MEASURED
    assert statuses[(0, 1)] == CellStatus.DUPLICATE
    assert statuses[(0, 2)] == CellStatus.MEASURED
    assert statuses[(0, 3)] == CellStatus.MEASURED
    assert statuses[(1, 0)] == CellStatus.MEASURED
    assert statuses[(1, 1)] == CellStatus.MEASURED
    assert statuses[(1, 2)] == CellStatus.NOT_SHOT_FILLED
    assert statuses[(1, 3)] == CellStatus.NOT_SHOT_FILLED

    overlap = coverage.cell(0, 1)
    assert len(overlap.observations) == 2
    assert overlap.source_parts == ["P-A-LEFT2", "P-B-TOP234"]
    assert [o.sample_number for o in overlap.observations] == [1, 1]
    assert [o.pcd_index for o in overlap.observations] == [1, 0]
    assert overlap.field_consistency["intensity"] is True
    assert overlap.identity_consistent is True

    # The reopened PCD keeps exactly one point per grid cell.
    assert cloud.points == 8
    assert cloud.pc_data["intensity"][1] == pytest.approx(1.25, abs=1e-6)
    assert PointCloud.decode_rgb(cloud.pc_data["rgb"][1:2])[0].tolist() == list(cell_rgb(0, 1))

    # Unphotographed cells carry the template NaN but are recorded as unshot.
    for col in (2, 3):
        record = coverage.cell(1, col)
        assert not record.observations
        assert record.filled_from_template
        assert np.isnan(cloud.pc_data["x"][4 + col])
        assert np.isnan(cloud.pc_data["intensity"][4 + col])
    assert coverage.unread_cells() == [(1, 2), (1, 3)]

    # The genuinely measured NaN pixel keeps its own evidence.
    real_nan = coverage.cell(1, 0)
    assert real_nan.status == CellStatus.MEASURED
    assert real_nan.observations[0].part_id == "P-A-LEFT2"
    assert real_nan.observations[0].sample_number == 4
    assert "intensity" in real_nan.nan_fields
    assert np.isnan(cloud.pc_data["intensity"][4])
    assert [(c.row, c.col) for c in coverage.measured_nan_cells()] == [(1, 0)]

    parts = coverage.parts([tile_a, tile_b])
    assert parts["P-B-TOP234"].observed_cells == [(0, 1), (0, 2), (0, 3)]
    assert parts["P-B-TOP234"].shared_cells == [(0, 1)]
    assert parts["P-A-LEFT2"].shared_cells == [(0, 1)]
    assert parts["P-A-LEFT2"].unobserved_in_range == []


def test_template_fill_never_uses_neighbour_values():
    tile_a, tile_b = build_scenario_a_tiles()
    template = FillTemplate(
        "sentinel",
        {
            "x": float("nan"),
            "y": float("nan"),
            "z": float("nan"),
            "intensity": 12345.0,
            "rgb": float("nan"),
        },
    )
    result = merge_tiles([tile_a, tile_b], (2, 4), fill_template=template)
    cloud = result.require_cloud()
    assert cloud.pc_data["intensity"][6] == 12345.0
    assert cloud.pc_data["intensity"][7] == 12345.0
    assert result.coverage.cell(1, 2).status == CellStatus.NOT_SHOT_FILLED
    # Neighbouring measured values are untouched.
    assert cloud.pc_data["intensity"][5] == pytest.approx(11.25, abs=1e-6)
    assert cloud.pc_data["intensity"][4] and np.isnan(cloud.pc_data["intensity"][4])


def test_official_pcd_binary_roundtrip_and_coverage_files(tmp_path):
    tile_a, tile_b = build_scenario_a_tiles()
    result = merge_tiles([tile_a, tile_b], (2, 4), fill_template=nan_template())
    pcd_path = tmp_path / "mosaic.pcd"
    result.save_cloud(pcd_path)  # binary default preserves packed rgb / NaN
    reloaded = PointCloud.from_path(pcd_path)
    assert reloaded.metadata.width == 4
    assert reloaded.metadata.height == 2
    assert PointCloud.decode_rgb(reloaded.pc_data["rgb"][1:2])[0].tolist() == list(cell_rgb(0, 1))
    assert np.isnan(reloaded.pc_data["intensity"][4])
    assert np.isnan(reloaded.pc_data["intensity"][6])

    csv_path, json_path = result.write_coverage(tmp_path, stem="coverage")
    csv_lines = csv_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(csv_lines) == 9  # header + 8 cells
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["status_counts"]["duplicate"] == 1
    assert payload["unread_cells"] == [[1, 2], [1, 3]]
    assert payload["parts"]["P-B-TOP234"]["shared_cells"] == [[0, 1]]

    report = result.render_report(title="test")
    assert "P-A-LEFT2" in report and "P-B-TOP234" in report and "样点号" in report


def test_conflicting_sample_numbers_report_both_raw_and_block_cloud():
    tile_a, tile_b = build_scenario_a_tiles(overlap_b_pid=901)
    result = merge_tiles([tile_a, tile_b], (2, 4), fill_template=nan_template())

    assert not result.ok
    assert result.cloud is None
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert (conflict.row, conflict.col) == (0, 1)
    assert [o.sample_number for o in conflict.observations] == [1, 901]
    assert [o.part_id for o in conflict.observations] == ["P-A-LEFT2", "P-B-TOP234"]
    assert conflict.identity_consistent is False
    assert any("样点号不同" in reason and "901" in reason for reason in conflict.conflict_reasons)

    report = result.render_report()
    assert "901" in report and "两次" in report and "不挑选前一次" in report

    with pytest.raises(MosaicConflictError) as excinfo:
        merge_tiles(
            [tile_a, tile_b],
            (2, 4),
            fill_template=nan_template(),
            config=MergeConfig(raise_on_conflict=True),
        )
    assert len(excinfo.value.conflicts) == 1


def test_field_mismatch_is_conflict_but_nan_matches_nan():
    # Same sample number, intensity NaN on both copies -> consistent duplicate.
    tile_a, tile_b = build_scenario_a_tiles()
    tile_a.cloud.pc_data["intensity"][1] = np.float32(np.nan)
    tile_b.cloud.pc_data["intensity"][0] = np.float32(np.nan)
    result = merge_tiles([tile_a, tile_b], (2, 4))
    overlap = result.coverage.cell(0, 1)
    assert overlap.status == CellStatus.DUPLICATE
    assert overlap.field_consistency["intensity"] is True
    assert result.ok

    # Same sample number but a real field difference -> conflict with per-field report.
    tile_b2 = build_scenario_a_tiles(overlap_b_z=0.99)[1]
    result2 = merge_tiles([build_scenario_a_tiles()[0], tile_b2], (2, 4))
    conflict = result2.conflicts[0]
    assert conflict.status == CellStatus.CONFLICT
    assert conflict.field_consistency["z"] is False
    assert any("字段 z 取值不一致" in reason for reason in conflict.conflict_reasons)


def test_schema_mismatch_and_bad_ranges_raise():
    tile_a, tile_b = build_scenario_a_tiles()
    other_fields = ("x", "y", "z", "label")
    other = make_cloud(
        3,
        1,
        {
            "x": np.array([1.0, 2.0, 3.0], np.float32),
            "y": np.zeros(3, np.float32),
            "z": np.zeros(3, np.float32),
            "label": np.array([1, 2, 3], np.uint32),
        },
        fields=other_fields,
    )
    bad_schema_tile = Tile("P-OTHER", other, 0, 1, 1, 4)
    with pytest.raises(TileSchemaError):
        merge_tiles([tile_a, bad_schema_tile], (2, 4))

    with pytest.raises(TileMosaicError):
        merge_tiles(
            [Tile("P-BAD-RANGE", tile_b.cloud, 0, 1, 0, 9)],  # col end outside grid
            (2, 4),
        )

    wrong_count_cloud = make_cloud(2, 2, cell_columns([(0, 0), (0, 1)]))  # 2 points for 4 cells
    with pytest.raises(TileSchemaError):
        merge_tiles([Tile("P-WRONG", wrong_count_cloud, 0, 2, 0, 2)], (2, 4))


def test_legacy_unorganized_concat_still_works():
    tile_a, tile_b = build_scenario_a_tiles()
    added = tile_a.cloud + tile_b.cloud
    assert added.metadata.height == 1
    assert added.points == 7
    concatenated = PointCloud.from_list([tile_a.cloud, tile_b.cloud])
    assert concatenated.metadata.height == 1
    assert concatenated.points == 7
    assert Encoding.BINARY_COMPRESSED is not None


def build_scenario_b():
    signed_columns = {
        "x": np.array([2.0], np.float32),
        "y": np.array([0.0], np.float32),
        "z": np.array([0.9], np.float32),
        "intensity": np.array([np.nan], np.float32),
        "point_id": np.array([3001], np.uint32),
    }
    signed_columns["rgb"] = pack_rgb([(255, 0, 0)])
    signed = Tile(
        "P-SGN-CELL3",
        make_cloud(1, 1, signed_columns),
        0,
        1,
        2,
        3,
        track_id="TRK-SIGNED",
        candidate_id="FIXED-CELL3",
    )

    r1_columns = {
        "x": np.array([0.0], np.float32),
        "y": np.array([0.0], np.float32),
        "z": np.array([1.0], np.float32),
        "intensity": np.array([np.nan], np.float32),
        "point_id": np.array([101], np.uint32),
    }
    r1_columns["rgb"] = pack_rgb([(0, 255, 0)])
    r1 = Tile("P-R1-TRACK", make_cloud(1, 1, r1_columns), 0, 1, 0, 1, track_id="TRK-R1")

    r2_columns = {
        "x": np.array([0.0], np.float32),
        "y": np.array([0.0], np.float32),
        "z": np.array([1.25], np.float32),
        "intensity": np.array([np.nan], np.float32),
        "point_id": np.array([202], np.uint32),
    }
    r2_columns["rgb"] = pack_rgb([(0, 200, 255)])
    r2 = Tile("P-R2-TRACK", make_cloud(1, 1, r2_columns), 0, 1, 0, 1, track_id="TRK-R2")

    sheet = HandoverSheet(
        [
            TrackHandover(
                "TRK-SIGNED",
                signed=True,
                candidates=(TranslationCandidate("FIXED-CELL3", 0, 0),),
            ),
            TrackHandover(
                "TRK-R1",
                candidates=(
                    TranslationCandidate("R1-C1", 0, 0),
                    TranslationCandidate("R1-C2", 0, 1),
                ),
            ),
            TrackHandover(
                "TRK-R2",
                candidates=(
                    TranslationCandidate("R2-C1", 0, 0),
                    TranslationCandidate("R2-C2", 0, 1),
                ),
            ),
        ]
    )
    return [signed, r1, r2], sheet


def test_rescan_candidate_enumeration_multi_solution_and_clashes():
    tiles, sheet = build_scenario_b()
    report = resolve_alignments(tiles, (1, 3), sheet, fill_template=nan_template())

    assert len(report.assignments) == 4
    assert report.conclusion() == "multiple"
    feasible_indices = [a.index for a in report.feasible_assignments()]
    assert feasible_indices == [1, 2]

    clash_cell1 = report.assignments[0]
    assert clash_cell1.choices == {"TRK-R1": "R1-C1", "TRK-R2": "R2-C1"}
    assert not clash_cell1.feasible
    assert [(c.row, c.col) for c in clash_cell1.result.conflicts] == [(0, 0)]
    cell0 = clash_cell1.result.coverage.cell(0, 0)
    assert [o.sample_number for o in cell0.observations] == [101, 202]
    assert cell0.field_consistency["intensity"] is True  # NaN == NaN
    assert cell0.field_consistency["z"] is False
    assert cell0.field_consistency["rgb"] is False
    assert any("样点号不同" in r for c in clash_cell1.result.conflicts for r in c.conflict_reasons)

    clash_cell2 = report.assignments[3]
    assert clash_cell2.choices == {"TRK-R1": "R1-C2", "TRK-R2": "R2-C2"}
    assert [(c.row, c.col) for c in clash_cell2.result.conflicts] == [(0, 1)]

    # The cell left unphotographed by a same-cell choice imposes no constraint.
    assert not clash_cell1.result.coverage.cell(0, 1).observations
    assert clash_cell1.result.coverage.cell(0, 1).status == CellStatus.NOT_SHOT_FILLED

    # Single track with either candidate always passes.
    signed, r1, r2 = tiles
    single_r1 = resolve_alignments([signed, r1], (1, 3), sheet)
    single_r2 = resolve_alignments([signed, r2], (1, 3), sheet)
    assert len(single_r1.assignments) == 2 and all(a.feasible for a in single_r1.assignments)
    assert len(single_r2.assignments) == 2 and all(a.feasible for a in single_r2.assignments)

    views = {(v["row"], v["col"]): v for v in report.cell_views()}
    assert views[(0, 0)]["candidate_dependent_sources"] is True
    assert views[(0, 1)]["candidate_dependent_sources"] is True
    assert views[(0, 2)]["candidate_dependent_sources"] is False
    signed_view = views[(0, 2)]["per_assignment"][0]["sources"][0]
    assert signed_view["sample_number"] == 3001

    payload = report.to_dict()  # must be JSON-serializable (NaN tolerated)
    json.dumps(payload, ensure_ascii=False, default=str)
    markdown = report.render_markdown()
    assert (
        "多解逐格报告" in markdown
        and "101" in markdown
        and "202" in markdown
        and "3001" in markdown
    )


def test_alignment_publish_gate_and_signed_choice(tmp_path):
    tiles, sheet = build_scenario_b()
    report = resolve_alignments(tiles, (1, 3), sheet)

    with pytest.raises(AlignmentNotUniqueError):
        report.publish_official()

    choice = {"TRK-R1": "R1-C1", "TRK-R2": "R2-C2"}  # feasible crossed assignment #1
    official = report.publish_official(choice)
    assert official.ok
    cloud = official.require_cloud()
    assert cloud.metadata.width == 3 and cloud.metadata.height == 1
    # Output fields are the measurement fields; the identity field stays in
    # the coverage/provenance table rather than the reopened grid PCD.
    assert "point_id" not in cloud.pc_data.dtype.names
    # Output fields exclude the identity field; placement matches the signed choice.
    assert cloud.pc_data["z"][0] == pytest.approx(1.0, abs=1e-6)
    assert PointCloud.decode_rgb(cloud.pc_data["rgb"][0:1])[0].tolist() == [0, 255, 0]
    assert cloud.pc_data["z"][1] == pytest.approx(1.25, abs=1e-6)
    assert PointCloud.decode_rgb(cloud.pc_data["rgb"][1:2])[0].tolist() == [0, 200, 255]
    assert cloud.pc_data["z"][2] == pytest.approx(0.9, abs=1e-6)
    assert PointCloud.decode_rgb(cloud.pc_data["rgb"][2:3])[0].tolist() == [255, 0, 0]
    assert np.isnan(cloud.pc_data["intensity"][0])
    assert [o.sample_number for o in official.coverage.cell(0, 2).observations] == [3001]

    with pytest.raises(MosaicConflictError):
        report.publish_official({"TRK-R1": "R1-C1", "TRK-R2": "R2-C1"})

    json_path = report.write_json(tmp_path / "alignment.json")
    assert json.loads(json_path.read_text(encoding="utf-8"))["conclusion"] == "multiple"
    report.write_markdown(tmp_path / "alignment.md")
    assert (tmp_path / "alignment.md").read_text(encoding="utf-8").count("按原部件追索差异") >= 3


def test_unique_alignment_auto_publishes():
    tiles, sheet = build_scenario_b()
    # Pin R2 to a single candidate (cell 2). Then only the crossed R1->cell1
    # combination is feasible; R1->cell2 clashes with R2 on sample numbers.
    sheet.tracks["TRK-R2"] = TrackHandover(
        "TRK-R2", candidates=(TranslationCandidate("R2-C2", 0, 1),)
    )
    report = resolve_alignments(tiles, (1, 3), sheet, fill_template=nan_template())
    assert report.conclusion() == "unique"
    official = report.publish_official()  # no explicit choice needed
    assert official.ok
    assert official.coverage.cell(0, 0).observations[0].part_id == "P-R1-TRACK"
    assert official.coverage.cell(0, 1).observations[0].part_id == "P-R2-TRACK"


def test_one_candidate_shifts_every_tile_of_a_track():
    def single_cell_cloud(z, sample_number, color) -> PointCloud:
        columns = {
            "x": np.array([0.0], np.float32),
            "y": np.array([0.0], np.float32),
            "z": np.array([z], np.float32),
            "intensity": np.array([1.0], np.float32),
            "point_id": np.array([sample_number], np.uint32),
        }
        columns["rgb"] = pack_rgb([color])
        return make_cloud(1, 1, columns)

    # One track split into two adjacent 1x1 archive tiles (local cols 0 and 1).
    tile_a = Tile(
        "P-MULTI-A",
        single_cell_cloud(1.0, 11, (1, 2, 3)),
        0,
        1,
        0,
        1,
        track_id="TRK-MULTI",
    )
    tile_b = Tile(
        "P-MULTI-B",
        single_cell_cloud(2.0, 12, (4, 5, 6)),
        0,
        1,
        1,
        2,
        track_id="TRK-MULTI",
    )
    sheet = HandoverSheet(
        [
            TrackHandover(
                "TRK-MULTI",
                candidates=(
                    TranslationCandidate("M-C0", 0, 0),
                    TranslationCandidate("M-C1", 0, 1),
                ),
            )
        ]
    )

    report = resolve_alignments([tile_a, tile_b], (1, 4), sheet)
    assert len(report.assignments) == 2

    choice_c0 = report.assignments[0]
    assert choice_c0.choices == {"TRK-MULTI": "M-C0"}
    assert all(tile.candidate_id == "M-C0" for tile in choice_c0.tiles)
    assert choice_c0.feasible
    assert choice_c0.result.coverage.cell(0, 0).observations[0].part_id == "P-MULTI-A"
    assert choice_c0.result.coverage.cell(0, 1).observations[0].part_id == "P-MULTI-B"

    choice_c1 = report.assignments[1]
    assert choice_c1.choices == {"TRK-MULTI": "M-C1"}
    assert all(tile.candidate_id == "M-C1" for tile in choice_c1.tiles)
    assert choice_c1.feasible
    # The shared +1 column translation moves BOTH tiles together.
    assert choice_c1.result.coverage.cell(0, 1).observations[0].part_id == "P-MULTI-A"
    assert choice_c1.result.coverage.cell(0, 2).observations[0].part_id == "P-MULTI-B"
    official = choice_c1.result.require_cloud()
    assert official.metadata.width == 4 and official.metadata.height == 1


def test_manifest_bundle_load_and_merge(tmp_path):
    tile_a, tile_b = build_scenario_a_tiles()
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    pa = tiles_dir / "P-A.pcd"
    pb = tiles_dir / "P-B.pcd"
    tile_a.cloud.save(pa, encoding=Encoding.BINARY)
    tile_b.cloud.save(pb, encoding=Encoding.BINARY)
    template_path = tmp_path / "fill_template.pcd"
    template_cloud = make_cloud(
        1,
        1,
        {name: np.array([np.nan], dtype=np.float32) for name in MEASUREMENT_FIELDS},
        fields=MEASUREMENT_FIELDS,
    )
    template_cloud.save(template_path, encoding=Encoding.BINARY)
    manifest = {
        "grid": {"rows": 2, "cols": 4},
        "identity_field": "point_id",
        "fill_template": "fill_template.pcd",
        "tiles": [
            {"part_id": "P-A", "file": "tiles/P-A.pcd", "row_range": [0, 2], "col_range": [0, 2]},
            {"part_id": "P-B", "file": "tiles/P-B.pcd", "row_range": [0, 1], "col_range": [1, 4]},
        ],
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    bundle = TileBundle.load(manifest_path)
    assert bundle.shape == (2, 4)
    assert len(bundle.tiles) == 2
    assert (
        bundle.fill_template is not None
        and bundle.fill_template.template_id == "bundle-fill-template"
    )
    result = bundle.merge()
    assert result.ok
    assert result.coverage.cell(0, 1).source_parts == ["P-A", "P-B"]


def test_demo_script_end_to_end(tmp_path):
    result = subprocess.run(
        [sys.executable, str(DEMO_SCRIPT), "--out", str(tmp_path / "out")],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    verification = json.loads(
        (tmp_path / "out" / "verification_report.json").read_text(encoding="utf-8")
    )
    assert verification["failed"] == 0, [c for c in verification["checks"] if not c["passed"]]
    assert (tmp_path / "out" / "scenario_a" / "mosaic_2x4_official.pcd").exists()
    assert (tmp_path / "out" / "scenario_a" / "coverage.csv").exists()
    assert (tmp_path / "out" / "scenario_b" / "alignment_report.md").exists()
    assert (tmp_path / "out" / "scenario_b" / "official_roll_1x3.pcd").exists()
    assert (tmp_path / "out" / "scenario_a_conflict" / "conflict_report.json").exists()
