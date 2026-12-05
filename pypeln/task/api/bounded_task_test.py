import asyncio
import typing as tp
from dataclasses import dataclass

import pypeln as pl
from pypeln.task.api.bounded import (
    BranchClosed,
    BoundedRouter,
    ReadBlock,
    RejectedEvidence,
    Routed,
    bounded_route,
)

run_test_async = pl.task.utils.run_test_async

INVENTORY = "inventory"
EVIDENCE = "evidence"
STRIP = "S1"


@dataclass(frozen=True)
class Detail:
    detail_id: str
    page: int
    pos: int
    marker: tp.Optional[str] = None


@dataclass(frozen=True)
class Marker:
    marker_id: str


@dataclass(frozen=True)
class StripDecl:
    strip_no: str
    keys: tp.Tuple[str, ...]
    round_no: int
    valid: tp.Optional[bool] = None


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
        if message.valid is not None:
            inbox.decide_strip(message.strip_no, valid=message.valid)
    elif isinstance(message, StripRevoke):
        inbox.revoke_strip(message.strip_no)
    elif isinstance(message, Evidence):
        await inbox.submit_evidence(
            message.evidence_no,
            origin_round=message.round_no,
            strip_no=message.strip_no,
        )


async def collect(messages, pending_limit: int = 2):
    async def source():
        for message in messages:
            yield message

    stage = bounded_route(
        scan_router,
        source(),
        pending_limit=pending_limit,
        channels=(INVENTORY, EVIDENCE),
        maxsize=4,
    )
    elements = [
        element
        async for element in stage.to_async_iterable(maxsize=4, return_index=True)
    ]
    return elements


def routed(elements):
    return [element.value for element in elements if isinstance(element.value, Routed)]


@run_test_async
async def test_revoked_strip_routes_both_details_and_keeps_page_order():
    # Two pages, one detail each, one shared strip. The evidence for page 2 is
    # read before the evidence for page 1, inverting page order at read time;
    # the evidence branch must still emit in true (page, pos) order.
    messages = [
        Detail("L1", page=1, pos=0),
        Detail("L2", page=2, pos=0, marker="M1"),
        Marker("M1"),
        StripDecl(STRIP, keys=("L1", "L2"), round_no=1),
        StripRevoke(STRIP),
        Evidence("E2", round_no=2, strip_no=STRIP),
        Evidence("E1", round_no=2, strip_no=STRIP),
    ]

    elements = await collect(messages)
    records = routed(elements)

    assert [record.record.detail_id for record in records] == ["L1", "L2"]
    assert all(record.channel == EVIDENCE for record in records)
    assert [record.kind for record in records] == ["void_evidence", "void_evidence"]

    by_id = {record.record.detail_id: record for record in records}
    assert (by_id["L1"].page, by_id["L1"].pos) == (1, 0)
    assert (by_id["L2"].page, by_id["L2"].pos) == (2, 0)
    assert by_id["L1"].admission < by_id["L2"].admission

    indexed = [
        element.index for element in elements if isinstance(element.value, Routed)
    ]
    assert indexed == [(1, 0), (2, 0)]


@run_test_async
async def test_stale_evidence_rejected_new_round_accepted():
    messages = [
        Detail("L1", page=1, pos=0),
        StripDecl(STRIP, keys=("L1",), round_no=1),
        StripRevoke(STRIP),
        Evidence("E-same", round_no=1, strip_no=STRIP),
        Evidence("E-same", round_no=2, strip_no=STRIP),
    ]

    elements = await collect(messages)
    rejections = [
        element.value
        for element in elements
        if isinstance(element.value, RejectedEvidence)
    ]

    assert len(rejections) == 1
    assert rejections[0].evidence_no == "E-same"
    assert rejections[0].origin_round == 1
    assert rejections[0].closed_round == 1

    records = routed(elements)
    assert len(records) == 1
    assert records[0].channel == EVIDENCE


@run_test_async
async def test_empty_branch_still_emits_closure():
    messages = [
        Detail("L1", page=1, pos=0),
        Detail("L2", page=2, pos=0),
        StripDecl(STRIP, keys=("L1", "L2"), round_no=1),
    ]

    async def valid_router(message, inbox: BoundedRouter):
        if isinstance(message, StripDecl):
            inbox.declare_strip(
                message.strip_no, keys=message.keys, round_no=message.round_no
            )
            inbox.decide_strip(message.strip_no, valid=True)
        else:
            await scan_router(message, inbox)

    async def source():
        for message in messages:
            yield message

    stage = bounded_route(
        valid_router,
        source(),
        pending_limit=2,
        channels=(INVENTORY, EVIDENCE),
    )
    elements = [element async for element in stage]

    closed = {
        signal.channel: signal.records
        for signal in elements
        if isinstance(signal, BranchClosed)
    }
    assert closed == {INVENTORY: 2, EVIDENCE: 0}

    records = [element for element in elements if isinstance(element, Routed)]
    assert [record.record.detail_id for record in records] == ["L1", "L2"]
    assert all(record.channel == INVENTORY for record in records)


@run_test_async
async def test_read_block_when_reserve_full_then_retain_returns():
    messages = [
        Detail("L1", page=1, pos=0, marker="M1"),
        Detail("L2", page=2, pos=0, marker="M2"),
        Detail("L3", page=3, pos=0),
        Marker("M1"),
        StripDecl(STRIP, keys=("L1", "L2", "L3"), round_no=1, valid=False),
        Marker("M2"),
    ]

    elements = await collect(messages, pending_limit=2)

    blocks = [
        element.value for element in elements if isinstance(element.value, ReadBlock)
    ]
    assert len(blocks) == 1
    assert blocks[0].key == "L3"
    assert blocks[0].occupied == 2
    assert blocks[0].limit == 2
    assert blocks[0].required_extra == 1

    records = routed(elements)
    assert [record.record.detail_id for record in records] == ["L1", "L2", "L3"]
    assert [record.admission for record in records] == [1, 2, 3]


@run_test_async
async def test_marker_arriving_while_head_parked_still_unblocks():
    messages = [
        Detail("L1", page=1, pos=0, marker="M1"),
        Detail("L2", page=2, pos=0, marker="M2"),
        Detail("L3", page=3, pos=0, marker="M3"),
        Marker("M1"),
        StripDecl(STRIP, keys=("L1", "L2", "L3"), round_no=1, valid=True),
        Marker("M2"),
        Marker("M3"),
    ]

    elements = await collect(messages, pending_limit=2)
    records = routed(elements)

    # L3 was parked behind L1/L2; its marker M3 arrived while parked and must
    # still be honored once the retain is returned, without reopening pages.
    assert [record.record.detail_id for record in records] == ["L1", "L2", "L3"]
    assert all(record.channel == INVENTORY for record in records)


@run_test_async
async def test_branch_output_order_independent_of_finalization_order():
    # L2 (page 2) becomes decidable before L1 (page 1); the inventory branch
    # still has to deliver L1 first because it owns the earlier admission.
    messages = [
        Detail("L1", page=1, pos=0, marker="M1"),
        Detail("L2", page=2, pos=0),
        StripDecl(STRIP, keys=("L1", "L2"), round_no=1),
        Marker("M1"),
    ]

    async def valid_router(message, inbox: BoundedRouter):
        if isinstance(message, StripDecl):
            inbox.declare_strip(
                message.strip_no, keys=message.keys, round_no=message.round_no
            )
            inbox.decide_strip(message.strip_no, valid=True)
        else:
            await scan_router(message, inbox)

    async def source():
        for message in messages:
            yield message

    stage = bounded_route(
        valid_router,
        source(),
        pending_limit=2,
        channels=(INVENTORY, EVIDENCE),
    )
    elements = [element async for element in stage]
    records = [element for element in elements if isinstance(element, Routed)]

    assert [record.record.detail_id for record in records] == ["L1", "L2"]


@run_test_async
async def test_probe_and_early_release_while_source_still_open():
    source_queue: asyncio.Queue = asyncio.Queue()

    async def source():
        while True:
            message = await source_queue.get()
            if message is None:
                return
            yield message

    stage = bounded_route(
        scan_router,
        source(),
        pending_limit=2,
        channels=(INVENTORY, EVIDENCE),
        maxsize=4,
    )
    router: BoundedRouter = stage.process_fn
    collected: tp.List[object] = []

    async def consume():
        async for element in stage.to_async_iterable(maxsize=4, return_index=True):
            collected.append(element.value)

    consumer = asyncio.ensure_future(consume())

    async def wait_until(predicate, timeout: float = 1.0):
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.001)
        raise AssertionError("condition not met before timeout")

    source_queue.put_nowait(Detail("L1", page=1, pos=0, marker="M1"))
    source_queue.put_nowait(Detail("L2", page=2, pos=0, marker="M2"))
    await wait_until(lambda: router.open_count == 2)

    # Both off-queue retains are occupied: a third open detail cannot fit.
    assert router.probe() is False
    assert router.probe(extra=0) is True

    source_queue.put_nowait(Detail("L3", page=3, pos=0, marker="M3"))
    await wait_until(lambda: any(isinstance(x, ReadBlock) for x in collected))

    block = next(x for x in collected if isinstance(x, ReadBlock))
    assert (block.occupied, block.limit, block.required_extra) == (2, 2, 1)
    assert router.open_count == 2

    # Releasing one wait finalizes L1 and returns its retain while the source
    # is still open; the parked L3 is then admitted without reopening a page.
    source_queue.put_nowait(Marker("M1"))
    source_queue.put_nowait(
        StripDecl(STRIP, keys=("L1", "L2", "L3"), round_no=1, valid=False)
    )
    await wait_until(
        lambda: any(
            isinstance(x, Routed) and x.record.detail_id == "L1" for x in collected
        )
    )
    await wait_until(lambda: router.open_count == 2 and router.probe() is False)

    early_ids = [
        x.record.detail_id for x in collected if isinstance(x, Routed)
    ]
    assert early_ids == ["L1"]
    assert not consumer.done()

    source_queue.put_nowait(Marker("M2"))
    source_queue.put_nowait(Marker("M3"))
    source_queue.put_nowait(None)
    await asyncio.wait_for(consumer, timeout=1.0)

    assert [x.record.detail_id for x in collected if isinstance(x, Routed)] == [
        "L1",
        "L2",
        "L3",
    ]
    assert {
        signal.channel: signal.records
        for signal in collected
        if isinstance(signal, BranchClosed)
    } == {INVENTORY: 0, EVIDENCE: 3}
