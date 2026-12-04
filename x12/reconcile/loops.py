"""Loop reconstruction evidence built on the ordinary x12 schema parser.

The reconciliation identity never comes from a parsed loop path (the resend
is explicitly allowed to re-tune loops).  This module nevertheless runs the
library's normal schema-driven parse and records the loop path of every REF
as structural corroboration, so the report can show how the same physical
occurrence sits in different loop containers across the two sends.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from x12.parser.loop import Loop
from x12.parser.parse import parse as ordinary_parse
from x12.schema.schema import Schema, Usage, by_segment, by_segment_element

from x12.reconcile.physical import PhysicalMessage, PhysicalSegment


def build_case_schema() -> Schema:
    """An 835-style schema covering the loops used by the case archives."""

    x12 = Schema("X12", Usage.REQUIRED)
    isa = x12.add_child("ISA", Usage.REQUIRED, by_segment("ISA"))
    gs = isa.add_child("GS", Usage.REQUIRED, by_segment("GS"))
    st = gs.add_child(
        "ST", Usage.REQUIRED, by_segment_element("ST", 1, ["835"])
    )
    st.add_child(
        "1000-PARTY",
        Usage.REQUIRED,
        by_segment_element("N1", 1, ["PR", "PE"]),
    )
    claim = st.add_child("2000-CLAIM", Usage.REQUIRED, by_segment("LX"))
    detail = claim.add_child("2100-CLP", Usage.REQUIRED, by_segment("CLP"))
    detail.add_child("2110-SVC", Usage.REQUIRED, by_segment("SVC"))
    gs.add_child("SE", Usage.REQUIRED, by_segment("SE"))
    isa.add_child("GE", Usage.REQUIRED, by_segment("GE"))
    x12.add_child("IEA", Usage.REQUIRED, by_segment("IEA"))
    return x12


def _dfs_segments(loop: Loop, path: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], object]]:
    current_path = path + (loop.schema.loop_name,)
    for segment in loop.segments:
        yield current_path, segment
    for child in loop.loops:
        yield from _dfs_segments(child, current_path)


def annotate_loop_paths(message: PhysicalMessage, x12_path: str | Path) -> None:
    """Populate ``PhysicalSegment.loop_path`` from the ordinary schema parse.

    The ST subtree of the schema parse lists its segments in physical order;
    the physical ST block is zipped against that ordered list by element
    vectors, which also resolves duplicate identical REF literals by order.
    """

    parsed_root = ordinary_parse(str(x12_path), build_case_schema())
    st_loops = parsed_root.find_loops("ST", recursive=True)
    if not st_loops or not message.st_blocks:
        return

    parsed_entries: list[tuple[tuple[str, ...], object]] = []
    for st_loop in st_loops:
        parsed_entries.extend(_dfs_segments(st_loop, ()))

    for block in message.st_blocks:
        physical_segments = list(block.segments)
        if physical_segments and physical_segments[-1].segment_id == "SE":
            physical_segments = physical_segments[:-1]

        matched = 0
        for path, parsed_segment in parsed_entries:
            if matched >= len(physical_segments):
                break
            physical_segment = physical_segments[matched]
            if list(parsed_segment.elements) == physical_segment.elements:
                physical_segment.loop_path = path
                matched += 1
            else:
                # Order drift (schema grammar differs from the fixture): stop
                # annotating rather than attaching a wrong path.
                break


def ref_loop_table(message: PhysicalMessage) -> list[dict]:
    return [
        {
            "st_seq": segment.st_seq,
            "raw": segment.raw,
            "loop_path": list(segment.loop_path),
        }
        for segment in message.ref_segments()
    ]
