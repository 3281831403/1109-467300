"""Element / composite evidence comparison across the two sends."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from x12.reconcile.physical import PhysicalSegment


@dataclass
class FieldEvidence:
    """The cited field evidence extracted from one physical segment."""

    segment_raw: str
    segment_id: str
    st_seq: Optional[int]
    element_tag: Optional[str]
    element_value: Optional[str]
    component_no: Optional[int]
    component_value: Optional[str]
    component_present: Optional[bool]
    component_vector: list[Optional[str]]
    full_element_vector: list[str]


def extract_field_evidence(
    segment: PhysicalSegment,
    element_tag: Optional[str] = None,
    component_no: Optional[int] = None,
) -> FieldEvidence:
    element_value: Optional[str] = None
    component_value: Optional[str] = None
    component_present: Optional[bool] = None
    component_vector: list[Optional[str]] = []

    element_index: Optional[int] = None
    if element_tag:
        element_index = segment.element_index_for_tag(element_tag)
        if element_index < len(segment.elements):
            element_value = segment.elements[element_index]
            component_vector = segment.normalized_components(element_index)
        if component_no is not None and element_index is not None:
            slot = segment.component_at(element_index, component_no)
            component_value = slot.value
            component_present = slot.present

    return FieldEvidence(
        segment_raw=segment.raw,
        segment_id=segment.segment_id,
        st_seq=segment.st_seq,
        element_tag=element_tag,
        element_value=element_value,
        component_no=component_no,
        component_value=component_value,
        component_present=component_present,
        component_vector=component_vector,
        full_element_vector=list(segment.elements),
    )


def normalized_segment_elements(segment: PhysicalSegment) -> list[str]:
    """Normalize a segment's elements for cross-archive comparison.

    Each composite element is re-joined on the canonical ``:`` component
    separator after splitting with the archive's own component separator, so
    a separator change (``A^^C`` vs ``A::C``) compares equal while empty
    component positions are preserved.
    """

    normalized: list[str] = []
    for element in segment.elements:
        parts = element.split(segment.separators.component)
        normalized.append(":".join(parts))
    return normalized


def segments_match_evidence(
    candidate: PhysicalSegment,
    cited: PhysicalSegment,
    element_tag: Optional[str] = None,
) -> bool:
    """Return True when the candidate carries the cited field text.

    With no element tag the whole normalized segment must match; with a tag
    only the cited composite/element is compared (component-structure aware).
    """

    if element_tag:
        candidate_index = candidate.element_index_for_tag(element_tag)
        cited_index = cited.element_index_for_tag(element_tag)
        if (
            candidate_index >= len(candidate.elements)
            or cited_index >= len(cited.elements)
        ):
            return False
        candidate_vector = candidate.normalized_components(candidate_index)
        cited_vector = cited.normalized_components(cited_index)
        return candidate_vector == cited_vector
    return normalized_segment_elements(candidate) == normalized_segment_elements(cited)
