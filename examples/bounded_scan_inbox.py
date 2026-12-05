"""
Bounded scan-station inbox built on `pl.task.bounded_route`.

Scenario:
* Two scanned pages, each contributing one review detail (L1 on page 1,
  L2 on page 2). L2 needs a marker that a later page provides.
* A single supplement strip covers both details, so its decision is
  registered only as whole-strip valid or whole-strip void.
* The inbox keeps at most 2 unfinished details outside the pipeline queues;
  resolving messages never take a retain, so a waiting head cannot block
  evidence that releases another wait.
* After the strip is revoked, an equivalent same-number evidence is replayed
  from the closed round (refused) and then submitted as a current-round
  original (accepted).
* Evidence is read with page 2 before page 1, but each branch keeps its own
  downstream order, so the evidence branch still emits L1 then L2 with true
  (page, pos) provenance. The inventory branch emits nothing yet still sends
  its closure signal.

Run with: python examples/bounded_scan_inbox.py
"""

import asyncio
from dataclasses import dataclass
from typing import Optional

import pypeln as pl
from pypeln.task.api.bounded import (
    BranchClosed,
    BoundedRouter,
    ReadBlock,
    RejectedEvidence,
    Routed,
    bounded_route,
)

INVENTORY = "inventory"
EVIDENCE = "evidence"
STRIP = "S1"


@dataclass(frozen=True)
class Detail:
    detail_id: str
    page: int
    pos: int
    marker: Optional[str] = None


@dataclass(frozen=True)
class Marker:
    marker_id: str


@dataclass(frozen=True)
class StripDecl:
    strip_no: str
    keys: tuple
    round_no: int


@dataclass(frozen=True)
class StripRevoke:
    strip_no: str


@dataclass(frozen=True)
class Evidence:
    evidence_no: str
    round_no: int
    strip_no: str


async def scan_router(message, inbox: BoundedRouter):
    if isinstance(message, Detail):
        deps = {("strip", STRIP)}
        if message.marker is not None:
            deps.add(message.marker)
        await inbox.hold(
            message.detail_id,
            message,
            page=message.page,
            pos=message.pos,
            deps=deps,
            strip_no=STRIP,
        )
    elif isinstance(message, Marker):
        inbox.provide_marker(message.marker_id)
    elif isinstance(message, StripDecl):
        inbox.declare_strip(
            message.strip_no, keys=message.keys, round_no=message.round_no
        )
    elif isinstance(message, StripRevoke):
        inbox.revoke_strip(message.strip_no)
    elif isinstance(message, Evidence):
        await inbox.submit_evidence(
            message.evidence_no,
            origin_round=message.round_no,
            strip_no=message.strip_no,
        )


async def main():
    messages = [
        Detail("L1", page=1, pos=0),
        Detail("L2", page=2, pos=0, marker="M1"),
        Marker("M1"),
        StripDecl(STRIP, keys=("L1", "L2"), round_no=1),
        StripRevoke(STRIP),
        # Read order across the two source pages is inverted here.
        Evidence("E2", round_no=2, strip_no=STRIP),
        Evidence("E1", round_no=2, strip_no=STRIP),
        # Same-number evidence replayed from the revoked round: must be refused.
        Evidence("E1", round_no=1, strip_no=STRIP),
    ]

    async def source():
        for message in messages:
            yield message

    stage = bounded_route(
        scan_router,
        source(),
        pending_limit=2,
        channels=(INVENTORY, EVIDENCE),
        maxsize=4,
    )

    async for element in stage.to_async_iterable(maxsize=4, return_index=True):
        value = element.value
        if isinstance(value, Routed):
            print(
                f"routed -> {value.channel:<9} {value.record.detail_id} "
                f"kind={value.kind:<13} provenance=page{value.page}#pos{value.pos} "
                f"admission={value.admission} element_index={element.index}"
            )
        elif isinstance(value, ReadBlock):
            print(
                f"read-block at {value.key!r}: retains {value.occupied}/"
                f"{value.limit}, need +{value.required_extra}"
            )
        elif isinstance(value, RejectedEvidence):
            print(
                f"rejected evidence {value.evidence_no!r} from closed round "
                f"{value.closed_round} (submitted round {value.origin_round})"
            )
        elif isinstance(value, BranchClosed):
            print(f"closed branch {value.channel!r} with {value.records} record(s)")


if __name__ == "__main__":
    asyncio.run(main())
