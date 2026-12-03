# -*- coding: utf-8 -*-
"""GSB1109-PERSONAL-59417 receipt QC coordinate audit report.

Runs the two work-order cases from the task statement through
``receipt_qc`` and prints the coordinates for the two already-oriented
display ports, the trace-back to original raster edges/area, the piexif
IFD conflict sample, the missing-orientation default policy, and the
old-film candidate selection with the ambiguity joint-range rule.

Run:  .venv/bin/python gsb59417_report.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import receipt_qc as rq


def line(title=""):
    print()
    print("=" * 78)
    if title:
        print(title)
        print("-" * 78)


def print_port(port):
    print("  [{0}] 源标签: {1}".format(port.port, port.source_label))
    for step in port.transform_chain:
        print("    · {0}".format(step))
    print("    => 显示口适用坐标(宽在前半开区间): {0}   显示帧 {1}×{2}   合法={3}".format(
        port.display_range,
        port.display_range.frame_width,
        port.display_range.frame_height,
        port.legal,
    ))
    print("    => 请求原框: {0} (面积 {1}) | 本口实际映射的主图原范围: {2} (原面积 {3})".format(
        port.requested_range, port.requested_area, port.source_range, port.source_area
    ))
    for trace in port.trace_chain:
        print("    ↩ {0}".format(trace))
    print("    方向来源: {0}".format(port.orientation_provenance))
    for note in port.notes:
        print("    ! {0}".format(note))


def scenario_a():
    line("场景一  主图 6×4 / EXIF 方向 6（顺时针显示）；缩略 4×2 裁自原 [1,5)×[1,3)，1:1，自身方向 2（水平镜像）")

    anchor = rq.map_cell(6, 1, 2, 6, 4)
    print("锚点核对: 原像素 (1,2) 经方向 6 顺时针 -> 主显示宽在前下标 {0}（工单期望 (1,1)）: {1}".format(
        anchor, "OK" if anchor == (1, 1) else "MISMATCH"))
    assert anchor == (1, 1)

    fixture_dir = tempfile.mkdtemp(prefix="gsb59417_scenario_a_")
    main_jpg = os.path.join(fixture_dir, "main_6x4_orient6.jpg")
    thumb_jpg = os.path.join(fixture_dir, "thumb_4x2_orient2.jpg")
    rq.write_exif_jpeg(main_jpg, size=(6, 4), orientation=6, ifd_size=(6, 4))
    rq.write_exif_jpeg(thumb_jpg, size=(4, 2), orientation=2, ifd_size=(4, 2))
    main_evidence = rq.inspect_jpeg_evidence(main_jpg, label="主图 JPEG", trusted_size=(6, 4))
    thumb_evidence = rq.inspect_jpeg_evidence(thumb_jpg, label="缩略 JPEG", trusted_size=(4, 2))
    print("读时走 piexif: 主图 {0}×{1} Orientation={2}；缩略 {3}×{4} Orientation={5}（与工单声明一致）".format(
        main_evidence.width, main_evidence.height, main_evidence.orientation,
        thumb_evidence.width, thumb_evidence.height, thumb_evidence.orientation))
    assert main_evidence.orientation == 6 and thumb_evidence.orientation == 2
    assert not main_evidence.issues and not thumb_evidence.issues

    main = rq.MainOrder(label="主图签收 JPEG（扫描仪原栅格）", width=main_evidence.width,
                         height=main_evidence.height, orientation=main_evidence.orientation,
                         orientation_source="piexif")
    thumb = rq.ThumbnailOrder(
        label="小预览 JPEG（4×2，自带 EXIF 方向 2）",
        width=thumb_evidence.width, height=thumb_evidence.height,
        crop=rq.Box(1, 5, 1, 3),
        scale=rq.IntegerScale.identity(),
        orientation=thumb_evidence.orientation,
    )
    order = rq.ReceiptOrder(main=main, thumbnail=thumb)

    for label, text in [("全覆盖框 A", "[1,3)×[1,3)"), ("部分出界框 B", "[0,3)×[0,2)")]:
        box = rq.parse_box(text)
        report = rq.audit_receipt_box(order, box)
        print()
        print("■ {0}: 质检原框 {1}（原面积 {2}）".format(label, box, box.area))
        print_port(report.main_port)
        if report.thumbnail_port is not None:
            print_port(report.thumbnail_port)
        else:
            print("  [thumbnail_display] 状态: {0} —— {1}".format(
                report.thumbnail_status, "; ".join(report.notes)))
        assert report.main_port.legal
        assert report.thumbnail_port is not None and report.thumbnail_port.legal

    line("场景一（续）  缺失缩略方向时的授权策略")
    thumb_no_default = rq.ThumbnailOrder(
        label="方向丢失的小预览", width=4, height=2, crop=rq.Box(1, 5, 1, 3))
    report_none = rq.audit_receipt_box(
        rq.ReceiptOrder(main=main, thumbnail=thumb_no_default), rq.Box(1, 3, 1, 3))
    print("无授权默认: 缩略状态={0}，缩略口交付={1}；主图口仍为 {2}".format(
        report_none.thumbnail_status, report_none.thumbnail_port is not None,
        report_none.main_port.display_range))
    assert report_none.thumbnail_status == rq.STATUS_UNRESOLVED_ORIENTATION
    assert report_none.thumbnail_port is None

    thumb_default = rq.ThumbnailOrder(
        label="工单授权默认方向=1 的小预览", width=4, height=2,
        crop=rq.Box(1, 5, 1, 3), default_orientation=1)
    report_default = rq.audit_receipt_box(
        rq.ReceiptOrder(main=main, thumbnail=thumb_default), rq.Box(1, 3, 1, 3))
    port = report_default.thumbnail_port
    print("工单明确默认方向 1: 缩略显示坐标 {0}（方向来源 {1}）".format(
        port.display_range, port.orientation_provenance))
    assert str(port.display_range) == "[0,2)×[0,2)"


def exif_conflict_sample():
    line("EXIF 读取走 piexif + 原 JPEG 普通读取：故意夹入 IFD 宽高对调样本")
    workdir = tempfile.mkdtemp(prefix="gsb59417_fixtures_")
    conflict_path = os.path.join(workdir, "main_ifd_swapped_6x4_but_ifd_4x6_o6.jpg")
    rq.write_exif_jpeg(conflict_path, size=(6, 4), orientation=6, ifd_size=(4, 6))
    evidence = rq.inspect_jpeg_evidence(conflict_path, label="冲突主图样本", trusted_size=(6, 4))
    print("文件: {0}".format(conflict_path))
    print("普通读取(Pillow/SOF)可信原栅格: {0}×{1}；piexif 读 Orientation={2}，IFD ImageWidth/Length={3}×{4}".format(
        evidence.ordinary_width, evidence.ordinary_height, evidence.orientation,
        evidence.ifd_width, evidence.ifd_height))
    for issue in evidence.issues:
        print("  ✗ 冲突报告 [{0}] {1}".format(issue.code, issue.message))
    assert any(issue.code == "IFD_DIMENSIONS_SWAPPED" for issue in evidence.issues)
    correct = rq.map_cell(evidence.orientation, 1, 2, evidence.width, evidence.height)
    wrong = rq.map_cell(evidence.orientation, 1, 2, evidence.ifd_width, evidence.ifd_height)
    print("采用可信原栅格 6×4（方向 6）: 原像素 (1,2) -> 显示 {0}，与工单锚点一致".format(correct))
    print("若错误套用 IFD 对调尺寸 4×6: 会得到 {0} —— 不允许用错误尺寸修回证据".format(wrong))
    assert correct == (1, 1) and wrong == (3, 1)

    thumb_path = os.path.join(workdir, "thumb_o2_4x2.jpg")
    rq.write_exif_jpeg(thumb_path, size=(4, 2), orientation=2)
    thumb_evidence = rq.inspect_jpeg_evidence(thumb_path, label="缩略样本")
    print("正常缩略样本: 栅格 {0}×{1}，piexif Orientation={2}，冲突={3}".format(
        thumb_evidence.width, thumb_evidence.height, thumb_evidence.orientation,
        [issue.code for issue in thumb_evidence.issues] or "无"))
    bundled = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests", "images", "02.jpg")
    bundled_evidence = rq.inspect_jpeg_evidence(bundled, label="仓库自带 02.jpg")
    print("仓库自带 tests/images/02.jpg 走同一读取路径: {0}×{1}，Orientation={2}".format(
        bundled_evidence.width, bundled_evidence.height, bundled_evidence.orientation))


def scenario_b():
    line("场景二  旧片批次：可信小图方向与裁切签条丢失，候选裁切/缩放/方向 + 人工核实配对")
    pairs = [
        rq.VerifiedPair(main_point=(2, 0), thumb_display_point=(1, 0)),
        rq.VerifiedPair(main_point=(1, 0), thumb_display_point=(2, 0)),
    ]
    candidates = [
        rq.Candidate("C0 原位裁片[1,4)×[0,2) + 方向1 正常", rq.Box(1, 4, 0, 2), 3, 2, 1,
                     rq.IntegerScale.identity(), note="工单给出的原位候选，无缩放"),
        rq.Candidate("C0 原位裁片[1,4)×[0,2) + 方向2 水平镜像", rq.Box(1, 4, 0, 2), 3, 2, 2,
                     rq.IntegerScale.identity(), note="工单给出的镜像候选"),
        rq.Candidate("C1 移一格裁片[2,5)×[0,2) + 方向1", rq.Box(2, 5, 0, 2), 3, 2, 1,
                     rq.IntegerScale.identity(), note="裁片右移一格候选，按像素中心验"),
        rq.Candidate("C1 移一格裁片[2,5)×[0,2) + 方向2", rq.Box(2, 5, 0, 2), 3, 2, 2,
                     rq.IntegerScale.identity(), note="裁片右移一格候选，按像素中心验"),
    ]
    resolution = rq.resolve_candidates(candidates, pairs)
    print("人工配对（原主图像素 -> 小图显示像素）:")
    for pair in pairs:
        print("  · 原 {0} -> 小图显示 {1}".format(pair.main_point, pair.thumb_display_point))
    print("候选逐件验证（同一缩略必须共用一个变换）:")
    for evaluation in resolution.evaluations:
        candidate = evaluation.candidate
        print("  ▸ {0}: 尺寸 {1}×{2} 裁切 {3} 缩放={4} 维度校验={5} => 全部配对={6}".format(
            candidate.candidate_id, candidate.thumb_width, candidate.thumb_height,
            candidate.crop, candidate.scale.describe(),
            "通过" if evaluation.dimension_valid else evaluation.dimension_problems,
            "通过" if evaluation.matches_all_pairs else "拒绝"))
        for check in evaluation.pair_checks:
            print("      配对 {0} 映射格集合 {1} 核实点 {2}: {3}".format(
                check.pair.main_point, sorted(check.mapped_cells),
                check.pair.thumb_display_point, "命中" if check.matched else "不命中"))
    survivor_ids = [candidate.candidate_id for candidate in resolution.survivors]
    print("结论: 合法候选 = {0}".format(survivor_ids))
    assert survivor_ids == ["C0 原位裁片[1,4)×[0,2) + 方向2 水平镜像"]
    print("  关键: 原 (2,0) 在方向1/2 下都落到小图 (1,0)（3 格宽的中列镜像不变）；")
    print("        原 (1,0) 在方向1 下为 (0,0)，仅方向2 水平镜像给出核实的 (2,0)，故唯一选镜像；")
    print("        移一格裁片下原 (2,0) 只映到 (0,0)/(2,0)，且原 (1,0) 已出裁片，按像素中心验拒绝。")

    audit_box = rq.Box(3, 6, 0, 2)
    audit = rq.audit_box_across_candidates(candidates, pairs, audit_box)
    print()
    print("■ 选区审单另一只框 {0}（部分落在缩略覆盖 [1,4)×[0,2) 外）".format(audit_box))
    for report in audit.reports:
        print("  合法候选 {0}:".format(report.candidate_id))
        print("    实际可映射原范围 = {0}，原面积 = {1}（请求框面积 {2}）".format(
            report.source_mappable, report.source_area, audit_box.area))
        print("    小图显示坐标 = {0}（帧 {1}×{2}，合法={3}）".format(
            report.display_range, report.display_range.frame_width,
            report.display_range.frame_height, report.legal))
        print("    沿回执回查原栅格边 = {0}".format(report.recovered_source))
        for note in report.notes:
            print("    ! {0}".format(note))
    assert audit.decision == rq.DECISION_UNIQUE
    assert str(audit.reports[0].display_range) == "[0,1)×[0,2)"

    line("场景二（续）  配对不足、多个候选仍存活时的报告纪律")
    ambiguous_pairs = [rq.VerifiedPair((2, 0), (1, 0))]
    ambiguous = rq.audit_box_across_candidates(candidates[:2], ambiguous_pairs, audit_box)
    print("仅用第一对 (2,0)->(1,0) 时，C0 正常 与 C0 镜像 同时存活，决策={0}".format(
        ambiguous.decision))
    print("各变换共同可核的主图原像素范围: {0}（共同原面积 {1}）".format(
        ambiguous.common_source, ambiguous.common_source_area))
    for candidate_id, joint_range in ambiguous.joint_display_ranges.items():
        print("  · 候选 {0} 对该共同范围的显示坐标: {1}".format(candidate_id, joint_range))
    print("候选差异（源坐标差集）: {0}".format(
        {key: [str(box) for box in pieces] for key, pieces in ambiguous.source_differences.items()}))
    print("不发布任何单一猜测图层坐标（guessed_coordinate = {0}）".format(
        ambiguous.guessed_coordinate))
    assert ambiguous.decision == rq.DECISION_AMBIGUOUS
    assert ambiguous.guessed_coordinate is None
    assert str(ambiguous.joint_display_ranges["C0 原位裁片[1,4)×[0,2) + 方向1 正常"]) == "[2,3)×[0,2)"
    assert str(ambiguous.joint_display_ranges["C0 原位裁片[1,4)×[0,2) + 方向2 水平镜像"]) == "[0,1)×[0,2)"


def main():
    print("GSB1109-PERSONAL-59417  质检框双显示口坐标审核报告")
    print("几何核心 receipt_qc.py；EXIF 读时走 piexif，原 JPEG 走普通读取(Pillow)")
    scenario_a()
    exif_conflict_sample()
    scenario_b()
    line("全部断言通过：两个显示口坐标、回查面积、IFD 冲突、默认方向策略、候选选择与歧义纪律均与工单一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
