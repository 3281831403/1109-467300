# -*- coding: utf-8 -*-
"""Human-readable and JSON rendering of the slot review."""

from __future__ import annotations

import json
from typing import Any, Dict, List

from . import intervals as ivmod
from .archive import DeviceArchive, archive_to_dict
from .model import Scenario, replay_release_sequence, CertificateLedger
from .planner import CaseReview, review_scenario


def _iv_list(intervals) -> str:
    if not intervals:
        return "（无）"
    return " ∪ ".join(ivmod.format_iv(iv) for iv in intervals)


def render_archive(archive: DeviceArchive) -> List[str]:
    lines = ["[设备档 · pyfdt 读取] %s" % archive.source]
    lines.append("  头表 /memreserve/ 预留（%d 条）:" % len(archive.reserves))
    if archive.reserves:
        for lo, hi in archive.reserves:
            lines.append("    %s  len=0x%x" % (ivmod.format_iv((lo, hi)), hi - lo))
    else:
        lines.append("    （无）")
    lines.append("  树内 reg 物理区 / 占用证（%d 个节点）:" % len(archive.regions))
    for region in archive.regions:
        tags = []
        if region.board_id:
            tags.append("board=%s" % region.board_id)
        if region.role:
            tags.append("role=%s" % region.role)
        if region.cert_id:
            tags.append("cert=%s" % region.cert_id)
        if region.signature:
            tags.append("sig=%s" % region.signature)
        if region.recognition:
            tags.append("recognition=%s" % region.recognition)
        lines.append("    %-22s %-22s %s" % (
            region.node_name, ivmod.format_iv(region.interval), " ".join(tags)))
        if region.note:
            lines.append("        %s" % region.note)
    return lines


def render_release_stages(scenario: Scenario) -> List[str]:
    lines: List[str] = []
    for board_id, board in scenario.boards.items():
        if not board.releases:
            continue
        lines.append("")
        lines.append("[解除记账] 板 %s 域 %s —— %s" % (
            board_id, ivmod.format_iv(board.domain), board.note))
        for stage in replay_release_sequence(board):
            if stage.release is None:
                lines.append("  初始: 占用并集 %s" % _iv_list(stage.occupied))
                lines.append("        域内空档 %s" % _iv_list(stage.free))
                continue
            rel = stage.release
            lines.append("  步骤%d 解除 %s 的一段 %s（%s）" % (
                stage.index, rel.cert_id, ivmod.format_iv(rel.segment), rel.note))
            cert = None
            ledger = CertificateLedger.after_releases(board, up_to=stage.index)
            own = ledger.active_segments(rel.cert_id)
            lines.append("        本证 %s 剩余段: %s" % (
                rel.cert_id, _iv_list(own)))
            lines.append("        全部证占用并集: %s" % _iv_list(stage.occupied))
            lines.append("        域内实际空档: %s" % _iv_list(stage.free))
            if stage.newly_freed:
                lines.append("        本步新腾空: %s" % _iv_list(stage.newly_freed))
            else:
                lines.append("        本步新腾空: 无（独立签字仍占同处）")
    return lines


def _render_plan_rows(plan, indent: str = "    ") -> List[str]:
    if plan is None:
        return [indent + "（无可行地址组）"]
    lines = [indent + "  request  start        length   interval"]
    for row in plan.rows():
        lines.append(indent + "  %-8s %-12s %-8s %s" % (
            row["request"], row["start_hex"], row["length_hex"], row["interval"]))
    return lines


def render_case(review: CaseReview) -> List[str]:
    case = review.case
    board = review.board
    lines = [""]
    lines.append("[复核] %s" % case.title)
    lines.append("  case=%s board=%s 域=%s" % (
        case.case_id, board.board_id, ivmod.format_iv(board.domain)))
    for state_review in review.states:
        state = state_review.state
        lines.append("  · 许可状态 %s：空闲 %s" % (
            state.name, _iv_list(state_review.free)))
        if state.note:
            lines.append("    （%s）" % state.note)
        if state_review.feasible:
            lines.append("    整批可安排，可一起采用的工序表（解 #1，共找到 %d 组，上限内）:"
                         % len(state_review.batch_solutions))
            lines.extend(_render_plan_rows(state_review.plan, indent="      "))
        else:
            lines.append("    整批不可安排。")
        for request in case.requests:
            singles = state_review.single_solutions.get(request.name, [])
            if singles:
                row = singles[0].rows()[0]
                lines.append("    单张 %-3s 条件解: start=%s length=%s %s" % (
                    request.name, row["start_hex"], row["length_hex"], row["interval"]))
            else:
                lines.append("    单张 %-3s 在本状态也无槽位" % request.name)
    lines.append("  · 跨状态固定地址（先定一组、旧证最后怎么认都用得上）:")
    lines.append("    所有状态空闲的公共交集: %s" % _iv_list(review.common_free))
    if review.robust is not None and review.robust_verified():
        lines.append("    存在稳健固定组（同一组地址在每个许可状态下都不撞占用），工序表:")
        lines.extend(_render_plan_rows(review.robust, indent="      "))
    elif not review.common_free:
        lines.append("    不存在稳健固定组：各状态空闲的公共交集为空，")
        lines.append("    任何固定起点都会在至少一种旧证认法下撞上占用。")
    else:
        lines.append("    不存在稳健固定组：公共空闲虽非空，但这批请求在公共空闲内")
        lines.append("    仍无法互不重叠地一起放下（约束与单状态整批失败相同）。")
    return lines


def render_report(archive: DeviceArchive, scenario: Scenario) -> str:
    lines: List[str] = []
    lines.append("=" * 78)
    lines.append("GSB1109-PERSONAL-62750 相邻工序同批占位复核（64 位区间，区间运算）")
    lines.append("=" * 78)
    lines.extend(render_archive(archive))
    lines.extend(render_release_stages(scenario))
    reviews = review_scenario(scenario)
    for review in reviews:
        lines.extend(render_case(review))
    lines.append("")
    lines.append("=" * 78)
    lines.append("结论要点：K@0x1000/0x1000 + L@0x2000/0x1000 为 CLEAR 板同批可行组；")
    lines.append("两左半请求整批不可发；旧证两态下 L 分别条件落在 0x1000 / 0x2000，")
    lines.append("无跨状态固定起点；M 中段解除被独立 R 抵消，R 解除后才空出 [0x2000,0x3000)。")
    lines.append("=" * 78)
    return "\n".join(lines)


def _assignment_dict(assignment) -> Dict[str, Any]:
    return assignment.as_row()


def review_to_dict(review: CaseReview) -> Dict[str, Any]:
    return {
        "case_id": review.case.case_id,
        "title": review.case.title,
        "board_id": review.board.board_id,
        "domain": ivmod.format_iv(review.board.domain),
        "requests": [
            {"name": r.name, "size": r.size, "align": r.align,
             "allowed": [ivmod.format_iv(x) for x in r.allowed], "note": r.note}
            for r in review.case.requests
        ],
        "states": [
            {
                "name": s.state.name,
                "note": s.state.note,
                "free": [ivmod.format_iv(x) for x in s.free],
                "batch_feasible": s.feasible,
                "batch_plans": [
                    [_assignment_dict(a) for a in plan.assignments]
                    for plan in s.batch_solutions
                ],
                "first_batch_plan": (
                    [_assignment_dict(a) for a in s.plan.assignments]
                    if s.plan else None
                ),
                "single_plans": {
                    name: (
                        [_assignment_dict(plans[0].assignments[0])]
                        if plans else None
                    )
                    for name, plans in s.single_solutions.items()
                },
            }
            for s in review.states
        ],
        "common_free": [ivmod.format_iv(x) for x in review.common_free],
        "robust_plan": (
            [_assignment_dict(a) for a in review.robust.assignments]
            if review.robust else None
        ),
        "robust_verified": review.robust_verified(),
    }


def full_report_dict(archive: DeviceArchive, scenario: Scenario) -> Dict[str, Any]:
    stages: List[Dict[str, Any]] = []
    for board_id, board in scenario.boards.items():
        if not board.releases:
            continue
        for stage in replay_release_sequence(board):
            stages.append({
                "board_id": board_id,
                "step": stage.index,
                "release": (
                    {"cert_id": stage.release.cert_id,
                     "segment": ivmod.format_iv(stage.release.segment)}
                    if stage.release else None
                ),
                "occupied": [ivmod.format_iv(x) for x in stage.occupied],
                "free": [ivmod.format_iv(x) for x in stage.free],
                "newly_freed": [ivmod.format_iv(x) for x in stage.newly_freed],
            })
    return {
        "archive": archive_to_dict(archive),
        "release_stages": stages,
        "reviews": [review_to_dict(r) for r in review_scenario(scenario)],
    }


def render_json(archive: DeviceArchive, scenario: Scenario, indent: int = 2) -> str:
    return json.dumps(full_report_dict(archive, scenario),
                      ensure_ascii=False, indent=indent)
