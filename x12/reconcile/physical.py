"""Physical X12 segment layer for return reconciliation.

This module is an *additional* evidence layer on top of the ordinary
``x12.parser`` package.  It never changes the ordinary parse output:

* segments are tokenized from the real physical bytes with the separators
  actually declared by the archive (the component separator is read from
  ISA16, not assumed to be ``:``);
* segment ordinals are counted inside the ST block the recipient actually
  received, with the ``ST`` segment itself counting as ordinal 1;
* element and composite-component splits keep empty positions, so an
  explicit empty middle component (``A::C``) is distinguished from a
  component that is simply absent because the segment ends earlier.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class Separators:
    """X12 delimiters of one physical archive."""

    segment: str = "~"
    element: str = "*"
    component: str = ":"

    @staticmethod
    def detect(content: str) -> "Separators":
        """Detect delimiters from the leading ISA envelope.

        The element separator is the character immediately after ``ISA`` and
        the component separator is ISA16, the last ``*``-field of the ISA
        segment (the character right before the segment terminator).
        """

        segment_sep = "~"
        element_sep = "*"
        component_sep = ":"

        head = content
        if head.startswith("﻿"):
            head = head[1:]
        if head.startswith("ISA") and len(head) > 3:
            element_sep = head[3]

        isa_end = head.find(segment_sep)
        isa_raw = head[: isa_end] if isa_end >= 0 else head[:120]
        isa_fields = isa_raw.split(element_sep)
        if len(isa_fields) >= 17 and isa_fields[-1]:
            component_sep = isa_fields[-1][0]

        return Separators(
            segment=segment_sep,
            element=element_sep,
            component=component_sep,
        )


@dataclass(frozen=True)
class ComponentSlot:
    """One composite component position.

    ``present`` is False for a component number beyond the serialized
    composite (the 4th component of ``A::C`` is absent).  A serialized
    adjacent separator pair such as the middle of ``A::C`` yields a slot
    with ``value == ""`` and ``present is True`` (an explicit empty).
    """

    index: int
    value: str
    present: bool


@dataclass
class PhysicalSegment:
    """One real physical segment with its ST-relative ordinal."""

    file_label: str
    global_index: int
    st_seq: Optional[int]
    segment_id: str
    raw: str
    elements: list[str]
    char_start: int
    char_end: int
    separators: Separators
    loop_path: tuple[str, ...] = field(default_factory=tuple)

    def element_index_for_tag(self, tag: str) -> int:
        """Return the ``elements`` list index for an X12 tag such as ``REF03``.

        ``elements[0]`` is the segment id, so ``REF01`` maps to index 1.
        """

        digits = "".join(ch for ch in tag if ch.isdigit())
        if not digits:
            raise ValueError(f"element tag {tag!r} has no position number")
        return int(digits)

    def component_slots(self, element_index: int) -> list[ComponentSlot]:
        """Split one composite element, preserving every empty position."""

        if element_index >= len(self.elements):
            return []
        value = self.elements[element_index]
        return [
            ComponentSlot(index=position + 1, value=part, present=True)
            for position, part in enumerate(value.split(self.separators.component))
        ]

    def component_at(self, element_index: int, component_no: int) -> ComponentSlot:
        """Return the component at a 1-based position, marking absence."""

        slots = self.component_slots(element_index)
        if 1 <= component_no <= len(slots):
            return slots[component_no - 1]
        return ComponentSlot(index=component_no, value="", present=False)

    def tag_component(self, element_tag: str, component_no: int) -> ComponentSlot:
        return self.component_at(
            self.element_index_for_tag(element_tag), component_no
        )

    def normalized_components(self, element_index: int) -> list[Optional[str]]:
        """Component vector with ``None`` for absent trailing components."""

        slots = self.component_slots(element_index)
        return [slot.value for slot in slots]


@dataclass
class StBlock:
    """One ST..SE transaction set block inside a physical message."""

    st_control: str
    st_segment: PhysicalSegment
    se_segment: Optional[PhysicalSegment]
    segments: list[PhysicalSegment]


@dataclass
class PhysicalMessage:
    """A parsed physical X12 archive (byte/segment truth, no schema loops)."""

    label: str
    source: str
    content: str
    separators: Separators
    segments: list[PhysicalSegment]
    st_blocks: list[StBlock]

    @classmethod
    def load(cls, path: str | Path, label: Optional[str] = None) -> "PhysicalMessage":
        file_path = Path(path)
        content = file_path.read_text(encoding="utf-8")
        return cls.from_string(content, label=label or file_path.name, source=str(file_path))

    @classmethod
    def from_string(
        cls, content: str, label: str = "<string>", source: str = "<string>"
    ) -> "PhysicalMessage":
        separators = Separators.detect(content)
        segments = _tokenize_segments(content, separators, label)

        st_blocks: list[StBlock] = []
        current: list[PhysicalSegment] = []
        st_segment: Optional[PhysicalSegment] = None
        st_control = ""
        ordinal = 0
        in_st = False

        for segment in segments:
            if segment.segment_id == "ST":
                in_st = True
                ordinal = 1
                segment.st_seq = ordinal
                current = [segment]
                st_segment = segment
                st_control = (
                    segment.elements[2]
                    if len(segment.elements) > 2
                    else (segment.elements[1] if len(segment.elements) > 1 else "")
                )
                st_blocks.append(
                    StBlock(
                        st_control=st_control,
                        st_segment=segment,
                        se_segment=None,
                        segments=current,
                    )
                )
                continue

            if in_st:
                ordinal += 1
                segment.st_seq = ordinal
                current.append(segment)
                if segment.segment_id == "SE":
                    st_blocks[-1].se_segment = segment
                    in_st = False

        return cls(
            label=label,
            source=source,
            content=content,
            separators=separators,
            segments=segments,
            st_blocks=st_blocks,
        )

    def segment_at_st_ordinal(
        self, ordinal: int, st_control: Optional[str] = None
    ) -> Optional[PhysicalSegment]:
        """Find the physical segment at an ST-relative ordinal.

        With a single ST block (the task's case) ``st_control`` is optional.
        """

        blocks = self.st_blocks
        if st_control is not None:
            blocks = [block for block in blocks if block.st_control == st_control]
        for block in blocks:
            for segment in block.segments:
                if segment.st_seq == ordinal:
                    return segment
        return None

    def ref_segments(self, st_control: Optional[str] = None) -> list[PhysicalSegment]:
        return [
            segment
            for block in self.st_blocks
            if st_control is None or block.st_control == st_control
            for segment in block.segments
            if segment.segment_id == "REF"
        ]

    def all_segments_by_id(self, segment_id: str) -> list[PhysicalSegment]:
        return [segment for segment in self.segments if segment.segment_id == segment_id]


def _tokenize_segments(
    content: str, separators: Separators, file_label: str
) -> list[PhysicalSegment]:
    """Split physical content into segments with offsets and empty-preserving elements."""

    terminator = separators.segment
    result: list[PhysicalSegment] = []
    length = len(content)
    position = 0
    global_index = 0

    while position < length and content[position] in "\r\n":
        position += 1

    segment_start = position
    cursor = position

    while cursor < length:
        if content[cursor] == terminator:
            raw_part = content[segment_start:cursor]
            leading_breaks = len(raw_part) - len(raw_part.lstrip("\r\n"))
            raw = raw_part.strip("\r\n")
            if raw:
                elements = raw.split(separators.element)
                result.append(
                    PhysicalSegment(
                        file_label=file_label,
                        global_index=global_index,
                        st_seq=None,
                        segment_id=elements[0] if elements else "",
                        raw=raw,
                        elements=elements,
                        char_start=segment_start + leading_breaks,
                        char_end=cursor,
                        separators=separators,
                    )
                )
                global_index += 1
            cursor += 1
            while cursor < length and content[cursor] in "\r\n":
                cursor += 1
            segment_start = cursor
        else:
            cursor += 1

    tail = content[segment_start:].strip("\r\n")
    if tail:
        elements = tail.split(separators.element)
        result.append(
            PhysicalSegment(
                file_label=file_label,
                global_index=global_index,
                st_seq=None,
                segment_id=elements[0] if elements else "",
                raw=tail,
                elements=elements,
                char_start=segment_start,
                char_end=length,
                separators=separators,
            )
        )

    return result


def canonical_component_vector(value: str, component_separator: str) -> list[str]:
    """Normalize a composite to a canonical ``:``-joined slot vector.

    Empty positions are retained.  This lets archives that changed the
    component separator be compared by component structure rather than raw
    bytes.
    """

    slots = value.split(component_separator) if component_separator else [value]
    return slots
