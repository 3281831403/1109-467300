# -*- coding: utf-8 -*-
"""Acceptance tests for GSB1109-PERSONAL-59417 receipt coordinate audit.

Every numeric anchor in the work order is asserted here, including the
orientation-6 pixel anchor, the two scenario-A boxes on both display ports,
the batch pair-driven candidate selection, the shifted-crop center check,
the ambiguity joint-range rule, integer-scale pixel-center groups, and the
deliberate swapped-IFD conflict sample read through piexif.
"""

import sys
from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import receipt_qc as rq


def make_main_order():
    return rq.MainOrder(label="主图签收件", width=6, height=4, orientation=6)


def make_thumb_order(orientation=2, default=None):
    return rq.ThumbnailOrder(
        label="小预览 4x2",
        width=4,
        height=2,
        crop=rq.Box(x0=1, x1=5, y0=1, y1=3),
        scale=rq.IntegerScale.identity(),
        orientation=orientation,
        default_orientation=default,
    )


def test_spec_anchor_orientation6_pixel_center():
    assert rq.parse_box("[1,5)×[1,3)") == rq.Box(1, 5, 1, 3)
    assert rq.map_cell(6, 1, 2, width=6, height=4) == (1, 1)
    mapped = rq.map_box(6, rq.Box(1, 2, 2, 3), 6, 4)
    assert mapped.as_integer_box() == rq.Box(1, 2, 1, 2)


def test_eight_orientation_cell_table_matches_spec_anchor():
    expected = {
        1: (1, 2),
        2: (4, 2),
        3: (4, 1),
        4: (1, 1),
        5: (2, 1),
        6: (1, 1),
        7: (1, 4),
        8: (2, 4),
    }
    for orientation, expected_cell in expected.items():
        assert rq.map_cell(orientation, 1, 2, 6, 4) == expected_cell, orientation
        assert rq.display_dimensions(orientation, 6, 4) == (
            (4, 6) if orientation in rq.SWAP_AXIS_ORIENTATIONS else (6, 4)
        )


PILLOW_METHOD = {
    1: None,
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


@pytest.mark.parametrize("width,height", [(6, 4), (5, 3), (7, 2)])
@pytest.mark.parametrize("orientation", list(range(1, 9)))
def test_cell_mappings_agree_with_pillow_transpose(width, height, orientation):
    image = Image.new("L", (width, height))
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            pixels[x, y] = y * width + x + 1
    method = PILLOW_METHOD[orientation]
    shown = image if method is None else image.transpose(method)
    shown_pixels = shown.load()
    shown_width, shown_height = shown.size
    for y in range(height):
        for x in range(width):
            value = y * width + x + 1
            pillow_location = None
            for sy in range(shown_height):
                for sx in range(shown_width):
                    if shown_pixels[sx, sy] == value:
                        pillow_location = (sx, sy)
                        break
                if pillow_location is not None:
                    break
            assert pillow_location == rq.map_cell(orientation, x, y, width, height), (
                orientation, (x, y)
            )


@pytest.mark.parametrize("orientation", list(range(1, 9)))
def test_box_and_cell_roundtrip_all_orientations(orientation):
    width, height = 8, 6
    box = rq.Box(1, 5, 0, 4)
    mapped = rq.map_box(orientation, box, width, height)
    assert rq.trace_range_back(mapped, width, height) == box
    frame_w, frame_h = rq.display_dimensions(orientation, width, height)
    for x, y in box.cells():
        display_cell = rq.map_cell(orientation, x, y, width, height)
        assert rq.point_inside_frame(display_cell, frame_w, frame_h)
        back = rq.map_cell(
            {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 8, 7: 7, 8: 6}[orientation],
            display_cell[0],
            display_cell[1],
            frame_w,
            frame_h,
        )
        assert back == (x, y)


def test_scenario_a_full_coverage_box_on_both_ports():
    order = rq.ReceiptOrder(main=make_main_order(), thumbnail=make_thumb_order())
    report = rq.audit_receipt_box(order, rq.parse_box("[1,3)×[1,3)"))
    assert report.thumbnail_status == rq.STATUS_DELIVERED

    main_port = report.main_port
    assert main_port.display_range == rq.MappedRange(
        1, 3, 1, 3, frame_width=4, frame_height=6, orientation=6
    )
    assert str(main_port.display_range) == "[1,3)×[1,3)"
    assert main_port.legal is True
    assert main_port.recovered_source == rq.Box(1, 3, 1, 3)
    assert main_port.recovered_source.area == 4

    thumb_port = report.thumbnail_port
    assert thumb_port.source_range == rq.Box(1, 3, 1, 3)
    assert thumb_port.source_area == 4
    assert thumb_port.display_range == rq.MappedRange(
        2, 4, 0, 2, frame_width=4, frame_height=2, orientation=2
    )
    assert str(thumb_port.display_range) == "[2,4)×[0,2)"
    assert thumb_port.legal is True
    assert thumb_port.recovered_source == rq.Box(1, 3, 1, 3)
    assert thumb_port.recovered_source.area == 4
    assert thumb_port.uncovered_ranges == ()
    assert thumb_port.orientation_provenance == "declared_exif"

    chain_text = "\n".join(thumb_port.transform_chain)
    assert "不继承主图方向" in chain_text
    assert "EXIF 2" in chain_text


def test_scenario_a_partial_out_of_bounds_box_clips_to_coverage():
    order = rq.ReceiptOrder(main=make_main_order(), thumbnail=make_thumb_order())
    report = rq.audit_receipt_box(order, rq.parse_box("[0,3)×[0,2)"))

    main_port = report.main_port
    assert str(main_port.display_range) == "[2,4)×[0,3)"
    assert main_port.display_range.frame_width == 4
    assert main_port.legal is True
    assert main_port.recovered_source == rq.Box(0, 3, 0, 2)
    assert main_port.recovered_source.area == 6

    thumb_port = report.thumbnail_port
    assert thumb_port.source_range == rq.Box(1, 3, 1, 2)
    assert thumb_port.source_area == 2
    assert str(thumb_port.display_range) == "[2,4)×[0,1)"
    assert thumb_port.display_range.x1 == 4 and thumb_port.display_range.frame_width == 4
    assert thumb_port.legal is True
    assert thumb_port.recovered_source == rq.Box(1, 3, 1, 2)
    assert thumb_port.recovered_source.area == 2
    assert sum(piece.area for piece in thumb_port.uncovered_ranges) == 4
    assert set(thumb_port.uncovered_ranges) == {
        rq.Box(0, 1, 0, 2),
        rq.Box(1, 3, 0, 1),
    }


def test_right_edge_equal_to_width_is_legal_but_points_are_strict():
    mapped = rq.map_box(6, rq.Box(0, 3, 0, 2), 6, 4)
    assert mapped.x1 == mapped.frame_width == 4
    assert mapped.is_inside_frame() is True
    assert rq.point_inside_frame((3, 0), 4, 6) is True
    assert rq.point_inside_frame((4, 0), 4, 6) is False
    assert rq.point_inside_frame((0, 6), 4, 6) is False
    assert rq.point_inside_frame((-1, 0), 4, 6) is False


def test_thumbnail_mirror_uses_own_frame_not_main_rotation():
    thumb = make_thumb_order()
    own_mirror = rq.map_source_range_to_thumb_display(thumb, rq.Box(1, 3, 1, 3), 2)
    assert str(own_mirror) == "[2,4)×[0,2)"
    inherited_main_rotation = rq.map_source_range_to_thumb_display(
        thumb, rq.Box(1, 3, 1, 3), 6
    )
    assert str(inherited_main_rotation) == "[0,2)×[0,2)"
    assert (
        inherited_main_rotation.frame_width,
        inherited_main_rotation.frame_height,
    ) == (2, 4)
    assert own_mirror != inherited_main_rotation


def test_missing_thumbnail_orientation_without_default_delivers_main_only():
    thumb = rq.ThumbnailOrder(
        label="无方向小图", width=4, height=2, crop=rq.Box(1, 5, 1, 3)
    )
    order = rq.ReceiptOrder(main=make_main_order(), thumbnail=thumb)
    report = rq.audit_receipt_box(order, rq.Box(1, 3, 1, 3))
    assert report.thumbnail_status == rq.STATUS_UNRESOLVED_ORIENTATION
    assert report.thumbnail_port is None
    assert report.main_port is not None
    assert str(report.main_port.display_range) == "[1,3)×[1,3)"
    assert any("只交可证主图" in note for note in report.notes)


def test_explicit_work_order_default_orientation_is_used_and_labeled():
    thumb = make_thumb_order(orientation=None, default=1)
    order = rq.ReceiptOrder(main=make_main_order(), thumbnail=thumb)
    report = rq.audit_receipt_box(order, rq.Box(1, 3, 1, 3))
    port = report.thumbnail_port
    assert port is not None
    assert port.orientation_provenance == "work_order_default"
    assert str(port.display_range) == "[0,2)×[0,2)"

    report_b = rq.audit_receipt_box(order, rq.Box(0, 3, 0, 2))
    assert str(report_b.thumbnail_port.display_range) == "[0,2)×[0,1)"


def test_batch_pair_pairs_share_one_transform_and_select_mirror():
    pairs = [
        rq.VerifiedPair(main_point=(2, 0), thumb_display_point=(1, 0)),
        rq.VerifiedPair(main_point=(1, 0), thumb_display_point=(2, 0)),
    ]
    candidates = [
        rq.Candidate("原位-正常", rq.Box(1, 4, 0, 2), 3, 2, 1),
        rq.Candidate("原位-水平镜像", rq.Box(1, 4, 0, 2), 3, 2, 2),
        rq.Candidate("移一格-正常", rq.Box(2, 5, 0, 2), 3, 2, 1),
        rq.Candidate("移一格-镜像", rq.Box(2, 5, 0, 2), 3, 2, 2),
    ]
    resolution = rq.resolve_candidates(candidates, pairs)
    by_id = {evaluation.candidate.candidate_id: evaluation for evaluation in resolution.evaluations}

    assert by_id["原位-正常"].matches_all_pairs is False
    assert by_id["原位-水平镜像"].matches_all_pairs is True
    assert by_id["移一格-正常"].matches_all_pairs is False
    assert by_id["移一格-镜像"].matches_all_pairs is False

    first_check = by_id["原位-正常"].pair_checks[0]
    assert first_check.mapped_cells == frozenset({(1, 0)})
    mirror_first = by_id["原位-水平镜像"].pair_checks[0]
    assert mirror_first.mapped_cells == frozenset({(1, 0)})
    second_mirror = by_id["原位-水平镜像"].pair_checks[1]
    assert second_mirror.mapped_cells == frozenset({(2, 0)})

    shifted_second = by_id["移一格-镜像"].pair_checks[1]
    assert shifted_second.mapped_cells == frozenset()
    assert "不在候选裁片" in shifted_second.reason

    assert [candidate.candidate_id for candidate in resolution.survivors] == ["原位-水平镜像"]


def test_batch_audit_box_partially_outside_reports_mappable_range_and_area():
    pairs = [
        rq.VerifiedPair((2, 0), (1, 0)),
        rq.VerifiedPair((1, 0), (2, 0)),
    ]
    candidates = [
        rq.Candidate("原位-正常", rq.Box(1, 4, 0, 2), 3, 2, 1),
        rq.Candidate("原位-水平镜像", rq.Box(1, 4, 0, 2), 3, 2, 2),
    ]
    audit = rq.audit_box_across_candidates(candidates, pairs, rq.Box(3, 6, 0, 2))
    assert audit.decision == rq.DECISION_UNIQUE
    assert audit.common_source == rq.Box(3, 4, 0, 2)
    assert audit.common_source_area == 2
    report = audit.reports[0]
    assert report.candidate_id == "原位-水平镜像"
    assert report.source_mappable == rq.Box(3, 4, 0, 2)
    assert report.source_area == 2
    assert str(report.display_range) == "[0,1)×[0,2)"
    assert report.legal is True
    assert report.recovered_source == rq.Box(3, 4, 0, 2)
    assert sum(piece.area for piece in report.uncovered_ranges) == 4


def test_ambiguous_candidates_report_joint_range_and_differences_only():
    pairs = [rq.VerifiedPair((2, 0), (1, 0))]
    candidates = [
        rq.Candidate("原位-正常", rq.Box(1, 4, 0, 2), 3, 2, 1),
        rq.Candidate("原位-水平镜像", rq.Box(1, 4, 0, 2), 3, 2, 2),
    ]
    audit = rq.audit_box_across_candidates(candidates, pairs, rq.Box(3, 6, 0, 2))
    assert audit.decision == rq.DECISION_AMBIGUOUS
    assert len(audit.resolution.survivors) == 2
    assert audit.guessed_coordinate is None
    assert audit.common_source == rq.Box(3, 4, 0, 2)
    assert audit.common_source_area == 2
    assert str(audit.joint_display_ranges["原位-正常"]) == "[2,3)×[0,2)"
    assert str(audit.joint_display_ranges["原位-水平镜像"]) == "[0,1)×[0,2)"
    for report in audit.reports:
        assert report.recovered_source == rq.Box(3, 4, 0, 2)


def test_no_legal_candidate_decision():
    pairs = [rq.VerifiedPair((0, 0), (0, 0))]
    candidates = [rq.Candidate("c1", rq.Box(1, 4, 0, 2), 3, 2, 2)]
    audit = rq.audit_box_across_candidates(candidates, pairs, rq.Box(0, 2, 0, 2))
    assert audit.decision == rq.DECISION_NONE
    assert audit.reports == ()
    assert audit.common_source is None


def test_integer_enlarge_maps_one_cell_to_group_of_centers():
    thumb = rq.ThumbnailOrder(
        label="放大2x", width=4, height=4, crop=rq.Box(0, 2, 0, 2),
        scale=rq.IntegerScale.enlarge(2), orientation=1,
    )
    group = rq.main_cell_to_thumb_display_cells(thumb, (0, 0))
    assert group == frozenset({(0, 0), (1, 0), (0, 1), (1, 1)})
    mapped = rq.map_source_range_to_thumb_display(thumb, rq.Box(0, 1, 0, 1), 1)
    assert str(mapped) == "[0,2)×[0,2)"
    assert rq.trace_thumb_display_to_main(thumb, mapped, 1) == rq.Box(0, 1, 0, 1)
    problems = thumb.scale.dimension_mismatches(2, 2, 4, 4)
    assert problems == ()
    bad = rq.ThumbnailOrder(
        label="坏尺寸", width=3, height=4, crop=rq.Box(0, 2, 0, 2),
        scale=rq.IntegerScale.enlarge(2), orientation=1,
    )
    assert bad.scale.dimension_mismatches(2, 2, 3, 4)


def test_integer_shrink_groups_source_centers_into_one_thumb_cell():
    normal = rq.ThumbnailOrder(
        label="缩小2x-正常", width=2, height=1, crop=rq.Box(0, 4, 0, 2),
        scale=rq.IntegerScale.shrink(2), orientation=1,
    )
    for point in [(0, 0), (1, 0), (0, 1), (1, 1)]:
        assert rq.main_cell_to_thumb_display_cells(normal, point) == frozenset({(0, 0)})
    for point in [(2, 0), (3, 0), (2, 1), (3, 1)]:
        assert rq.main_cell_to_thumb_display_cells(normal, point) == frozenset({(1, 0)})

    mirrored = rq.ThumbnailOrder(
        label="缩小2x-镜像", width=2, height=1, crop=rq.Box(0, 4, 0, 2),
        scale=rq.IntegerScale.shrink(2), orientation=2,
    )
    assert rq.main_cell_to_thumb_display_cells(mirrored, (0, 0)) == frozenset({(1, 0)})
    assert rq.main_cell_to_thumb_display_cells(mirrored, (2, 0)) == frozenset({(0, 0)})

    mapped = rq.map_source_range_to_thumb_display(normal, rq.Box(0, 4, 0, 2), 1)
    assert str(mapped) == "[0,2)×[0,1)"
    recovered = rq.trace_thumb_display_to_main(normal, mapped, 1)
    assert recovered == rq.Box(0, 4, 0, 2)

    mirrored_mapped = rq.map_source_range_to_thumb_display(mirrored, rq.Box(0, 4, 0, 2), 2)
    assert str(mirrored_mapped) == "[0,2)×[0,1)"
    assert rq.trace_thumb_display_to_main(mirrored, mirrored_mapped, 2) == rq.Box(0, 4, 0, 2)


def test_box_subtract_decomposition_partitions_area():
    box = rq.Box(0, 3, 0, 2)
    cover = rq.Box(1, 5, 1, 3)
    pieces = box.subtract(cover)
    assert sum(piece.area for piece in pieces) == box.area - box.intersect(cover).area
    union_cells = set()
    for piece in pieces:
        for cell in piece.cells():
            assert cell not in union_cells
            union_cells.add(cell)
    expected = {cell for cell in box.cells() if not cover.contains_cell(cell)}
    assert union_cells == expected


def test_exif_conflict_sample_reports_swap_and_keeps_trusted_raster(tmp_path):
    conflict_path = str(tmp_path / "swapped-ifd.jpg")
    rq.write_exif_jpeg(conflict_path, size=(6, 4), orientation=6, ifd_size=(4, 6))
    evidence = rq.inspect_jpeg_evidence(conflict_path, trusted_size=(6, 4))
    assert evidence.ordinary_width == 6 and evidence.ordinary_height == 4
    assert evidence.width == 6 and evidence.height == 4
    assert evidence.orientation == 6
    assert evidence.ifd_width == 4 and evidence.ifd_height == 6
    codes = [issue.code for issue in evidence.issues]
    assert "IFD_DIMENSIONS_SWAPPED" in codes

    order = rq.ReceiptOrder(
        main=rq.MainOrder(label=evidence.label, width=evidence.width, height=evidence.height,
                          orientation=evidence.orientation),
        issues=evidence.issues,
    )
    report = rq.audit_receipt_box(order, rq.Box(1, 2, 2, 3))
    assert report.main_port.display_range == rq.MappedRange(
        1, 2, 1, 2, frame_width=4, frame_height=6, orientation=6
    )
    assert rq.map_cell(6, 1, 2, evidence.width, evidence.height) == (1, 1)
    assert rq.map_cell(6, 1, 2, 4, 6) == (3, 1)

    thumb_path = str(tmp_path / "thumb-o2.jpg")
    rq.write_exif_jpeg(thumb_path, size=(4, 2), orientation=2)
    thumb_evidence = rq.inspect_jpeg_evidence(thumb_path)
    assert thumb_evidence.orientation == 2
    assert thumb_evidence.issues == ()


def test_piexif_reads_bundled_jpeg_orientation():
    bundled = REPO_ROOT / "tests" / "images" / "02.jpg"
    evidence = rq.inspect_jpeg_evidence(str(bundled))
    assert evidence.orientation == 1
    assert (evidence.width, evidence.height) == (400, 210)
