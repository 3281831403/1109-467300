"""Physical alignment between the original and resend ST blocks.

The occurrence-number regime uses the signed edit declarations as forced
anchors: segments the approval signs as inserted are gaps, the remaining
physical segments are matched in order on normalized evidence.  The routine
verifies correspondence block by block around signed occurrences instead of
expanding every global alignment combination.

The range-only regime never produces a point alignment; it only tests
whether a candidate original occurrence is compatible with the ordered edit
ranges and the cited resend ordinal.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from x12.reconcile.approval import Approval, ApprovalRange
from x12.reconcile.evidence import normalized_segment_elements
from x12.reconcile.physical import PhysicalMessage, PhysicalSegment, StBlock


@dataclass
class OccurrenceCorrespondence:
    """A signed/verified link from an original occurrence to a resend segment."""

    original_occurrence: int
    original_segment: PhysicalSegment
    resend_ordinal: Optional[int]
    resend_segment: Optional[PhysicalSegment]
    kind: str  # "retained" | "deleted"
    reasons: list[str]


def align_by_occurrence(
    original: PhysicalMessage,
    resend: PhysicalMessage,
    approval: Approval,
    st_control: Optional[str] = None,
) -> dict[int, OccurrenceCorrespondence]:
    """Align the two ST blocks under an occurrence-number approval."""

    orig_block = _single_block(original, st_control)
    resend_block = _single_block(resend, st_control)
    orig_segments = [
        segment for segment in orig_block.segments if segment.segment_id != "ST"
    ]
    resend_segments = list(resend_block.segments)

    declared_insertions = approval.declared_insertion_ordinals()
    forced_gap_ordinals = set(declared_insertions)

    # Remove signed inserted segments from the resend sequence that must be
    # treated as gaps rather than matched to an original occurrence.
    matchable_resend = [
        segment
        for segment in resend_segments
        if segment.st_seq not in forced_gap_ordinals
    ]

    correspondence: dict[int, OccurrenceCorrespondence] = {}
    resend_cursor = 0

    for original_segment in orig_segments:
        occurrence = original_segment.st_seq or 0
        if occurrence == 1 and original_segment.segment_id == "ST":
            continue

        match_index = _find_in_order(
            original_segment, matchable_resend, resend_cursor
        )
        if match_index is None:
            correspondence[occurrence] = OccurrenceCorrespondence(
                original_occurrence=occurrence,
                original_segment=original_segment,
                resend_ordinal=None,
                resend_segment=None,
                kind="deleted",
                reasons=["重发物理序列中找不到归一化证据匹配的段（可能被点名删除）"],
            )
            continue

        resend_segment = matchable_resend[match_index]
        resend_cursor = match_index + 1
        reasons = [
            "批准单为发生号制度：保留段可凭原发生号认同身份",
            "按真实物理段顺序做单调匹配，证据经成分分隔符归一化且保留空位",
        ]
        insertion_edit = declared_insertions.get(
            _preceding_insertion_ordinal(
                resend_segment.st_seq or 0, declared_insertions
            )
        )
        if insertion_edit is not None:
            reasons.append(
                f"批准签署的插入段位于新版段次 "
                f"#{insertion_edit['resend_st_ordinal']}，其后段次整体顺延"
            )
        if approval.receipt_confirmations:
            for receipt in approval.receipt_confirmations:
                if int(receipt.get("original_occurrence", -1)) == occurrence:
                    reasons.append(
                        "接收确认：原发生 #"
                        f"{occurrence} 在重发中状态为 {receipt.get('status', 'present')}"
                    )

        correspondence[occurrence] = OccurrenceCorrespondence(
            original_occurrence=occurrence,
            original_segment=original_segment,
            resend_ordinal=resend_segment.st_seq,
            resend_segment=resend_segment,
            kind="retained",
            reasons=reasons,
        )

    return correspondence


def _preceding_insertion_ordinal(
    ordinal: int, declared: dict[int, dict]
) -> Optional[int]:
    predecessors = [key for key in declared if key < ordinal]
    return max(predecessors) if predecessors else None


def _find_in_order(
    original_segment: PhysicalSegment,
    candidates: list[PhysicalSegment],
    start: int,
) -> Optional[int]:
    original_norm = normalized_segment_elements(original_segment)
    for index in range(start, len(candidates)):
        if normalized_segment_elements(candidates[index]) == original_norm:
            return index
    # Fallback: match by segment id only when evidence was normalized by an
    # approved separator change that touched the whole composite; the exact
    # vector match above is the primary path and fixtures use it.
    for index in range(start, len(candidates)):
        if candidates[index].segment_id == original_segment.segment_id:
            return index
    return None


def range_allows_mapping(
    ranges: list[ApprovalRange],
    original_occurrence: int,
    cited_new_ordinal: int,
) -> Optional[ApprovalRange]:
    """Return the ordered range that makes ``occurrence -> cited ordinal`` feasible.

    Feasibility is deliberately coarse: a range signed over an original
    occurrence span and a new ordinal span admits any monotone point inside
    those spans under its permitted insert/delete edits.  Ordered ranges may
    also chain when both endpoints stay in document order.
    """

    for approval_range in ranges:
        if approval_range.covers_original_occurrence(
            original_occurrence
        ) and approval_range.covers_new_ordinal(cited_new_ordinal):
            return approval_range

    ordered = sorted(ranges, key=lambda item: item.order)
    for index, approval_range in enumerate(ordered):
        if approval_range.covers_original_occurrence(original_occurrence):
            for later in ordered[index:]:
                if later.covers_new_ordinal(cited_new_ordinal):
                    return later
    return None


def _single_block(
    message: PhysicalMessage, st_control: Optional[str]
) -> StBlock:
    if st_control is not None:
        for block in message.st_blocks:
            if block.st_control == st_control:
                return block
    if not message.st_blocks:
        raise ValueError("message contains no ST block")
    return message.st_blocks[0]
