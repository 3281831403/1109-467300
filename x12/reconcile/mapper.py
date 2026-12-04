"""Reconcile recipient returns back to original X12 fields.

The orchestration follows the cabinet workflow from the task brief:

1. parse both physical archives (physical truth + the unchanged ordinary
   ``x12.parser.parse`` output as baseline);
2. check each return's cited position against the real segment at that
   position -- a claimed segment name that disagrees with the physical
   segment is recorded as a standalone conflict and never resolved by
   sliding to the next same-named segment;
3. map the citation through the signed approval:
   - occurrence regime -> signed original occurrence correspondence;
   - range regime -> enumerate every evidence- and range-feasible original
     REF (two identical literals => two feasible mappings, both reported);
4. recompute each group's attribution with the later named-occurrence /
   order-constrained return via the small group constraint solver.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from x12.parser.parse import parse as ordinary_parse
from x12.schema.schema import Schema, Usage, by_segment

from x12.reconcile.align import align_by_occurrence, range_allows_mapping
from x12.reconcile.approval import Approval, ReturnNotice, load_returns
from x12.reconcile.evidence import extract_field_evidence, segments_match_evidence
from x12.reconcile.grouping import GroupSolution, solve_group
from x12.reconcile.loops import annotate_loop_paths, ref_loop_table
from x12.reconcile.physical import PhysicalMessage, PhysicalSegment


@dataclass
class MappingCandidate:
    original_occurrence: int
    original_segment_raw: str
    original_st_control: str
    resend_ordinal: Optional[int]
    resend_segment_raw: str
    match_kind: str
    evidence: dict[str, Any]
    rationale: list[str] = field(default_factory=list)


@dataclass
class ConflictRecord:
    return_id: str
    group: str
    claimed_segment: str
    cited_ordinal: int
    actual_segment_id: str
    actual_raw: str
    next_same_name_ordinal: Optional[int]
    instruction: str = (
        "退件所称段名与真实物理位置冲突：单列冲突记录；"
        "不得滑动到下一个同名段，也不据此自动映射"
    )


@dataclass
class ReturnResult:
    notice_id: str
    group: str
    arrival_order: int
    citation: dict[str, Any]
    cited_segment: Optional[dict[str, Any]]
    evidence: dict[str, Any]
    conflict: Optional[ConflictRecord]
    candidates: list[MappingCandidate]
    status: str
    attributed_occurrence: Optional[int]
    rationale: list[str]
    lookalike_ordinals: list[int] = field(default_factory=list)


@dataclass
class GroupResult:
    group: str
    return_ids: list[str]
    before_domains: dict[str, list[int]]
    solution: Optional[GroupSolution]
    status: str
    notes: list[str]


@dataclass
class CaseResult:
    case_id: str
    case_dir: str
    approval_regime: str
    separators: dict[str, dict[str, str]]
    ordinary_parse_baseline: dict[str, Any]
    returns: list[ReturnResult]
    groups: list[GroupResult]
    conflicts: list[ConflictRecord]
    loop_evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "case_dir": self.case_dir,
            "approval_regime": self.approval_regime,
            "separators": self.separators,
            "ordinary_parse_baseline": self.ordinary_parse_baseline,
            "loop_evidence": self.loop_evidence,
            "returns": [_return_to_dict(item) for item in self.returns],
            "groups": [_group_to_dict(item) for item in self.groups],
            "conflicts": [_conflict_to_dict(item) for item in self.conflicts],
        }


def _candidate_to_dict(candidate: MappingCandidate) -> dict[str, Any]:
    return {
        "original_occurrence": candidate.original_occurrence,
        "original_segment_raw": candidate.original_segment_raw,
        "original_st_control": candidate.original_st_control,
        "resend_ordinal": candidate.resend_ordinal,
        "resend_segment_raw": candidate.resend_segment_raw,
        "match_kind": candidate.match_kind,
        "evidence": candidate.evidence,
        "rationale": candidate.rationale,
    }


def _conflict_to_dict(conflict: ConflictRecord) -> dict[str, Any]:
    return {
        "return_id": conflict.return_id,
        "group": conflict.group,
        "claimed_segment": conflict.claimed_segment,
        "cited_ordinal": conflict.cited_ordinal,
        "actual_segment_id": conflict.actual_segment_id,
        "actual_raw": conflict.actual_raw,
        "next_same_name_ordinal": conflict.next_same_name_ordinal,
        "instruction": conflict.instruction,
    }


def _return_to_dict(result: ReturnResult) -> dict[str, Any]:
    return {
        "notice_id": result.notice_id,
        "group": result.group,
        "arrival_order": result.arrival_order,
        "citation": result.citation,
        "cited_segment": result.cited_segment,
        "evidence": result.evidence,
        "conflict": _conflict_to_dict(result.conflict) if result.conflict else None,
        "candidates": [_candidate_to_dict(item) for item in result.candidates],
        "status": result.status,
        "attributed_occurrence": result.attributed_occurrence,
        "rationale": result.rationale,
        "lookalike_ordinals": result.lookalike_ordinals,
    }


def _group_to_dict(group: GroupResult) -> dict[str, Any]:
    return {
        "group": group.group,
        "return_ids": group.return_ids,
        "before_domains": group.before_domains,
        "status": group.status,
        "notes": group.notes,
        "solution": (
            {
                "assignment": group.solution.assignment,
                "unique": group.solution.unique,
                "solutions": group.solution.solutions,
                "notes": group.solution.notes,
            }
            if group.solution
            else None
        ),
    }


def build_ordinary_schema() -> Schema:
    """Flat envelope schema used only to run the untouched ordinary parser."""

    schema = Schema("X12", Usage.REQUIRED)
    for segment_id in ("ISA", "GS", "ST", "SE", "GE", "IEA"):
        schema.add_child(segment_id, Usage.REQUIRED, by_segment(segment_id))
    return schema


def ordinary_parse_baseline(path: Path) -> dict[str, Any]:
    """Run the library's normal parse and summarize its untouched output."""

    loop = ordinary_parse(str(path), build_ordinary_schema())
    st_loops = loop.find_loops("ST")
    summary: dict[str, Any] = {"st_block_count": len(st_loops), "st_blocks": []}
    for st_loop in st_loops:
        segment_ids = [segment.elements[0] for segment in st_loop.segments]
        ref_lines = [str(segment).rstrip("\n") for segment in st_loop.find_segments("REF")]
        summary["st_blocks"].append(
            {
                "segment_ids_in_st_loop": segment_ids,
                "ref_segments_ordinary_parse": ref_lines,
                "parser": "x12.parser.parse 默认 Context 普通解析；该输出原样保留，核对层不替换它",
            }
        )
    return summary


class Reconciler:
    """Reconcile one case directory containing the two archives and notices."""

    def __init__(self, case_dir: str | Path) -> None:
        self.case_dir = Path(case_dir)
        self.original = PhysicalMessage.load(self.case_dir / "original.x12", "original.x12")
        self.resend = PhysicalMessage.load(self.case_dir / "resend.x12", "resend.x12")
        self.approval = Approval.load(self.case_dir / "approval.json")
        self.notices = load_returns(self.case_dir / "returns.json")

    def reconcile(self) -> CaseResult:
        baseline = {
            "original": ordinary_parse_baseline(self.case_dir / "original.x12"),
            "resend": ordinary_parse_baseline(self.case_dir / "resend.x12"),
        }
        separators = {
            "original": _separators_dict(self.original),
            "resend": _separators_dict(self.resend),
        }

        annotate_loop_paths(self.original, self.case_dir / "original.x12")
        annotate_loop_paths(self.resend, self.case_dir / "resend.x12")
        loop_evidence = {
            "note": "循环路径由 x12.parser 按案例 schema 重建，仅作结构佐证；"
            "原身份不以当前循环路径为键（重发获准调整循环）",
            "original_refs": ref_loop_table(self.original),
            "resend_refs": ref_loop_table(self.resend),
        }

        correspondences = None
        if self.approval.regime == "occurrence":
            correspondences = align_by_occurrence(
                self.original, self.resend, self.approval
            )

        return_results: list[ReturnResult] = []
        conflicts: list[ConflictRecord] = []

        for notice in sorted(self.notices, key=lambda item: item.arrival_order):
            result = self._reconcile_one(notice, correspondences)
            return_results.append(result)
            if result.conflict is not None:
                conflicts.append(result.conflict)

        groups = self._resolve_groups(return_results)

        return CaseResult(
            case_id=self.approval.case_id or self.case_dir.name,
            case_dir=str(self.case_dir),
            approval_regime=self.approval.regime,
            separators=separators,
            ordinary_parse_baseline=baseline,
            loop_evidence=loop_evidence,
            returns=return_results,
            groups=groups,
            conflicts=conflicts,
        )

    def _reconcile_one(
        self,
        notice: ReturnNotice,
        correspondences: Optional[dict[int, Any]],
    ) -> ReturnResult:
        cited_segment = self.resend.segment_at_st_ordinal(
            notice.new_st_ordinal, notice.st_control
        )
        citation = {
            "claim_segment": notice.claim_segment,
            "new_st_ordinal": notice.new_st_ordinal,
            "element_tag": notice.element_tag,
            "component_no": notice.component_no,
            "quoted_text": notice.quoted_text,
            "st_control": notice.st_control,
        }
        cited_dict = _segment_summary(cited_segment) if cited_segment else None

        evidence = (
            _evidence_dict(
                extract_field_evidence(
                    cited_segment, notice.element_tag, notice.component_no
                )
            )
            if cited_segment is not None
            else {}
        )

        rationale: list[str] = []
        conflict: Optional[ConflictRecord] = None

        if cited_segment is None:
            return ReturnResult(
                notice_id=notice.id,
                group=notice.group,
                arrival_order=notice.arrival_order,
                citation=citation,
                cited_segment=None,
                evidence=evidence,
                conflict=None,
                candidates=[],
                status="cited_position_missing",
                attributed_occurrence=None,
                rationale=[
                    f"重发中按 ST 起算的段次 #{notice.new_st_ordinal} 没有物理段"
                ],
            )

        if cited_segment.segment_id != notice.claim_segment:
            next_same = _next_same_name_ordinal(
                self.resend, notice.claim_segment, notice.new_st_ordinal
            )
            conflict = ConflictRecord(
                return_id=notice.id,
                group=notice.group,
                claimed_segment=notice.claim_segment,
                cited_ordinal=notice.new_st_ordinal,
                actual_segment_id=cited_segment.segment_id,
                actual_raw=cited_segment.raw,
                next_same_name_ordinal=next_same,
            )
            rationale.append(
                f"【冲突单列】退件称 #{notice.new_st_ordinal} 为 "
                f"`{notice.claim_segment}`，但该真实物理段是 "
                f"`{cited_segment.segment_id}`（字节 `{cited_segment.raw}`）；"
                f"其后下一个同名 `{notice.claim_segment}` 在 #{next_same}，"
                "按规则不滑动、不据此映射。"
            )
            return ReturnResult(
                notice_id=notice.id,
                group=notice.group,
                arrival_order=notice.arrival_order,
                citation=citation,
                cited_segment=cited_dict,
                evidence={},
                conflict=conflict,
                candidates=[],
                status="conflict",
                attributed_occurrence=None,
                rationale=rationale,
                lookalike_ordinals=[],
            )

        lookalikes = _literal_lookalike_ordinals(
            self.resend, cited_segment, notice.element_tag
        )

        if self.approval.regime == "occurrence":
            return self._map_occurrence_regime(
                notice, cited_segment, cited_dict, evidence, rationale, lookalikes,
                correspondences,
            )

        return self._map_range_regime(
            notice, cited_segment, cited_dict, evidence, rationale, lookalikes
        )

    def _map_occurrence_regime(
        self,
        notice: ReturnNotice,
        cited_segment: PhysicalSegment,
        cited_dict: dict[str, Any],
        evidence: dict[str, Any],
        rationale: list[str],
        lookalikes: list[int],
        correspondences: dict[int, Any],
    ) -> ReturnResult:
        declared_insertions = self.approval.declared_insertion_ordinals()
        if notice.new_st_ordinal in declared_insertions:
            edit = declared_insertions[notice.new_st_ordinal]
            rationale.append(
                f"退件引用的新版段次 #{notice.new_st_ordinal} 是批准单签署的"
                f"插入段（{edit.get('note', edit.get('op'))}）；"
                "该段是重发新增物理段，不持有原发生号，不能凭同字面/段名认作原 REF。"
            )
            return ReturnResult(
                notice_id=notice.id,
                group=notice.group,
                arrival_order=notice.arrival_order,
                citation=_citation_dict(notice),
                cited_segment=cited_dict,
                evidence=evidence,
                conflict=None,
                candidates=[],
                status="inserted_segment",
                attributed_occurrence=None,
                rationale=rationale,
                lookalike_ordinals=lookalikes,
            )

        reverse = {
            correspondence.resend_ordinal: occurrence
            for occurrence, correspondence in correspondences.items()
            if correspondence.resend_ordinal is not None
        }
        occurrence = reverse.get(notice.new_st_ordinal)
        if occurrence is None:
            rationale.append(
                f"新版段次 #{notice.new_st_ordinal} 不在任何签署原发生的对齐对应上"
            )
            return ReturnResult(
                notice_id=notice.id,
                group=notice.group,
                arrival_order=notice.arrival_order,
                citation=_citation_dict(notice),
                cited_segment=cited_dict,
                evidence=evidence,
                conflict=None,
                candidates=[],
                status="unresolved",
                attributed_occurrence=None,
                rationale=rationale,
                lookalike_ordinals=lookalikes,
            )

        correspondence = correspondences[occurrence]
        original_segment = correspondence.original_segment
        evidence_ok = segments_match_evidence(
            original_segment, cited_segment, notice.element_tag
        )
        candidate = MappingCandidate(
            original_occurrence=occurrence,
            original_segment_raw=original_segment.raw,
            original_st_control=self.original.st_blocks[0].st_control,
            resend_ordinal=notice.new_st_ordinal,
            resend_segment_raw=cited_segment.raw,
            match_kind="signed_occurrence",
            evidence={
                "cited": evidence,
                "original_field": _evidence_dict(
                    extract_field_evidence(
                        original_segment, notice.element_tag, notice.component_no
                    )
                ),
                "evidence_match": evidence_ok,
            },
            rationale=list(correspondence.reasons)
            + [
                "引用位置的真实新版段与对齐原段的复合成分槽结构一致"
                if evidence_ok
                else "警告：引用字段证据与对齐原段不一致，需人工复核"
            ],
        )
        rationale.extend(candidate.rationale)
        if lookalikes:
            rationale.append(
                "重发中同字面 REF 还出现在新版段次 "
                f"{lookalikes}（含前段前插入段）；身份由签署发生号 + 物理对齐 + "
                "成分证据共同决定，不按字面、循环路径或段名认定。"
            )

        return ReturnResult(
            notice_id=notice.id,
            group=notice.group,
            arrival_order=notice.arrival_order,
            citation=_citation_dict(notice),
            cited_segment=cited_dict,
            evidence=evidence,
            conflict=None,
            candidates=[candidate],
            status="mapped_unique",
            attributed_occurrence=occurrence,
            rationale=rationale,
            lookalike_ordinals=lookalikes,
        )

    def _map_range_regime(
        self,
        notice: ReturnNotice,
        cited_segment: PhysicalSegment,
        cited_dict: dict[str, Any],
        evidence: dict[str, Any],
        rationale: list[str],
        lookalikes: list[int],
    ) -> ReturnResult:
        candidates: list[MappingCandidate] = []

        if notice.names_original_occurrence is not None:
            occurrence = notice.names_original_occurrence
            original_segment = self.original.segment_at_st_ordinal(occurrence)
            if original_segment is None or original_segment.segment_id != notice.claim_segment:
                rationale.append(
                    f"后续退件点名原发生 #{occurrence}，但该位置不是 "
                    f"`{notice.claim_segment}`"
                )
            else:
                evidence_ok = segments_match_evidence(
                    original_segment, cited_segment, notice.element_tag
                )
                candidates.append(
                    MappingCandidate(
                        original_occurrence=occurrence,
                        original_segment_raw=original_segment.raw,
                        original_st_control=self.original.st_blocks[0].st_control,
                        resend_ordinal=notice.new_st_ordinal,
                        resend_segment_raw=cited_segment.raw,
                        match_kind="named_anchor",
                        evidence={
                            "cited": evidence,
                            "original_field": _evidence_dict(
                                extract_field_evidence(
                                    original_segment,
                                    notice.element_tag,
                                    notice.component_no,
                                )
                            ),
                            "evidence_match": evidence_ok,
                        },
                        rationale=[
                            "后续到的退件直接点名已知原发生 #"
                            f"{occurrence}，构成签署锚点",
                            "引用的新版物理段证据与被点名原段一致",
                        ],
                    )
                )
                rationale.append(
                    f"退件 {notice.id} 由点名原发生 #{occurrence} 直接锚定"
                )

        else:
            for original_segment in self.original.ref_segments():
                occurrence = original_segment.st_seq or 0
                if not segments_match_evidence(
                    original_segment, cited_segment, notice.element_tag
                ):
                    continue
                covering = range_allows_mapping(
                    self.approval.ranges, occurrence, notice.new_st_ordinal
                )
                if covering is None:
                    continue
                candidates.append(
                    MappingCandidate(
                        original_occurrence=occurrence,
                        original_segment_raw=original_segment.raw,
                        original_st_control=self.original.st_blocks[0].st_control,
                        resend_ordinal=notice.new_st_ordinal,
                        resend_segment_raw=cited_segment.raw,
                        match_kind="range_evidence",
                        evidence={
                            "cited": evidence,
                            "original_field": _evidence_dict(
                                extract_field_evidence(
                                    original_segment,
                                    notice.element_tag,
                                    notice.component_no,
                                )
                            ),
                            "evidence_match": True,
                            "approved_range": covering.label or f"range#{covering.order}",
                        },
                        rationale=[
                            "字段文本/成分证据与该原 REF 完全相同（两个 REF 字面可完全一致）",
                            f"获准的有序编辑范围「{covering.label}」"
                            f"（原发生区间 {covering.original_occurrence_range}、"
                            f"新版段次区间 {covering.new_ordinal_range}，"
                            f"允许 {', '.join(covering.permitted_edits)}）"
                            "支持该粗略对齐",
                            "范围批准单没有点式签署对应，无法仅凭相同文本区分它与另一个同字面 REF",
                        ],
                    )
                )
            if len(candidates) >= 2:
                rationale.append(
                    "【先列两个可行映射】相同文本与获准编辑使该新版退件可同时映射到 "
                    + "、".join(f"原发生#{item.original_occurrence}" for item in candidates)
                    + "；在后续点名/次序退件到达前不预先二选一。"
                )

        if candidates:
            status = "mapped_unique" if len(candidates) == 1 and notice.names_original_occurrence is not None else (
                "ambiguous" if len(candidates) > 1 else "mapped_unique"
            )
            attributed = candidates[0].original_occurrence if status == "mapped_unique" else None
        else:
            status = "unresolved"
            attributed = None
            rationale.append("没有同时满足证据与编辑范围的原 REF 候选")

        return ReturnResult(
            notice_id=notice.id,
            group=notice.group,
            arrival_order=notice.arrival_order,
            citation=_citation_dict(notice),
            cited_segment=cited_dict,
            evidence=evidence,
            conflict=None,
            candidates=candidates,
            status=status,
            attributed_occurrence=attributed,
            rationale=rationale,
            lookalike_ordinals=lookalikes,
        )

    def _resolve_groups(
        self, return_results: list[ReturnResult]
    ) -> list[GroupResult]:
        groups: dict[str, list[ReturnResult]] = {}
        for result in return_results:
            groups.setdefault(result.group or "_default", []).append(result)

        group_results: list[GroupResult] = []
        for group, results in sorted(groups.items()):
            notices = [
                notice for notice in self.notices if (notice.group or "_default") == group
            ]
            before_domains = {
                result.notice_id: [
                    candidate.original_occurrence for candidate in result.candidates
                ]
                for result in results
            }
            cited_ordinals = {
                result.notice_id: result.citation["new_st_ordinal"] for result in results
            }

            if all(result.status == "conflict" for result in results):
                group_results.append(
                    GroupResult(
                        group=group,
                        return_ids=[result.notice_id for result in results],
                        before_domains=before_domains,
                        solution=None,
                        status="conflict_only",
                        notes=["组内退件全部命中段名/位置冲突；冲突已单列，不强制映射"],
                    )
                )
                continue

            solution = solve_group(group, notices, before_domains, cited_ordinals)
            for result in results:
                if solution.unique and result.notice_id in solution.assignment:
                    chosen = solution.assignment[result.notice_id]
                    result.attributed_occurrence = chosen
                    if result.status == "ambiguous":
                        result.status = "group_resolved"
                        result.rationale.append(
                            "【整组重算】同组后续退件点名已知原发生并给出相对次序约束，"
                            f"一一对应且物理次序单调的唯一解把本退件归属到原发生 #{chosen}"
                        )
                    elif result.status == "mapped_unique" and result.notice_id in {
                        notice.id for notice in notices if notice.names_original_occurrence is not None
                    }:
                        result.status = "named_anchor_confirmed"
            group_results.append(
                GroupResult(
                    group=group,
                    return_ids=[result.notice_id for result in results],
                    before_domains=before_domains,
                    solution=solution,
                    status="resolved_unique" if solution.unique else "ambiguous",
                    notes=list(solution.notes),
                )
            )
        return group_results


def _citation_dict(notice: ReturnNotice) -> dict[str, Any]:
    return {
        "claim_segment": notice.claim_segment,
        "new_st_ordinal": notice.new_st_ordinal,
        "element_tag": notice.element_tag,
        "component_no": notice.component_no,
        "quoted_text": notice.quoted_text,
        "st_control": notice.st_control,
    }


def _separators_dict(message: PhysicalMessage) -> dict[str, str]:
    return {
        "segment": message.separators.segment,
        "element": message.separators.element,
        "component": message.separators.component,
        "detected_from": "ISA envelope (ISA element sep / ISA16 component sep)",
    }


def _segment_summary(segment: PhysicalSegment) -> dict[str, Any]:
    return {
        "global_index": segment.global_index,
        "st_seq": segment.st_seq,
        "segment_id": segment.segment_id,
        "raw": segment.raw,
        "elements": segment.elements,
        "char_start": segment.char_start,
        "char_end": segment.char_end,
        "loop_path": list(segment.loop_path),
    }


def _evidence_dict(evidence) -> dict[str, Any]:
    return {
        "segment_raw": evidence.segment_raw,
        "segment_id": evidence.segment_id,
        "st_seq": evidence.st_seq,
        "element_tag": evidence.element_tag,
        "element_value": evidence.element_value,
        "component_no": evidence.component_no,
        "component_value": evidence.component_value,
        "component_present": evidence.component_present,
        "component_vector": evidence.component_vector,
        "full_element_vector": evidence.full_element_vector,
    }


def _next_same_name_ordinal(
    message: PhysicalMessage, segment_id: str, after_ordinal: int
) -> Optional[int]:
    candidates = [
        segment.st_seq
        for segment in message.segments
        if segment.segment_id == segment_id and (segment.st_seq or 0) > after_ordinal
    ]
    return min(candidates) if candidates else None


def _literal_lookalike_ordinals(
    message: PhysicalMessage, cited: PhysicalSegment, element_tag: Optional[str]
) -> list[int]:
    ordinals: list[int] = []
    for segment in message.ref_segments():
        if segment.st_seq == cited.st_seq:
            continue
        if segments_match_evidence(segment, cited, element_tag):
            if segment.st_seq is not None:
                ordinals.append(segment.st_seq)
    return sorted(ordinals)


def reconcile_case_dir(case_dir: str | Path) -> CaseResult:
    return Reconciler(case_dir).reconcile()


def write_json(result: CaseResult, output_path: str | Path) -> Path:
    output = Path(output_path)
    output.write_text(
        json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return output
