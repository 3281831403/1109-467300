import asyncio
import os

import pytest

from aiofile import (
    ACTIVE, PUBLISHED, REVOKED, WRITING, CoverageError, PublishedError,
    SegmentStore, UnreadableRangeError,
)


@pytest.fixture
def store_maker(aio_file_maker, tmp_path):
    async def make(length: int, name: str = "pool.bin", mode: str = "w+b"):
        path = str(tmp_path / name)
        afp = await aio_file_maker(path, mode)
        store = SegmentStore(afp, length)
        await store.open()
        return store

    return make


def gate_write(afp, *, block=()):
    gate = asyncio.Event()
    original = afp.write_bytes
    blocked = set(block)

    async def gated(data: bytes, offset: int = 0) -> int:
        if data in blocked:
            await gate.wait()
        return await original(data, offset)

    afp.write_bytes = gated
    return gate, original


async def test_submit_carries_real_offset_and_provenance(store_maker):
    store = await store_maker(8)
    handle = await store.submit(
        b"abcdefgh", 0, source="node-a", base_version="vol-1",
    )
    await handle

    assert handle.state == ACTIVE
    assert handle.offset == 0
    evidence = store.evidence(3)
    assert evidence.source == "node-a"
    assert evidence.base_version == "vol-1"
    assert evidence.logical_start == 0
    assert evidence.logical_end == 8
    assert await store.read_bytes(8, 0) == b"abcdefgh"


async def test_half_written_future_is_not_collected(store_maker):
    store = await store_maker(8)
    afp = store._aio_file
    gate, _ = gate_write(afp, block=(b"abcdefgh",))

    handle = await store.submit(
        b"abcdefgh", 0, source="node-a", base_version="vol-1",
    )
    assert handle.state == WRITING
    assert store.readable_ranges() == ()
    with pytest.raises(UnreadableRangeError):
        store.evidence(0)

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(store.seal(), timeout=0.1)

    gate.set()
    revision = await store.seal()
    assert revision.version == 1
    assert revision.base_version == "vol-1"
    assert handle.state == PUBLISHED


async def test_dispute_revoke_and_full_seal_scenario(store_maker):
    # Original file is 16 bytes long.
    store = await store_maker(16)
    afp = store._aio_file
    # Only 甲's second half stays in flight.
    # Only 甲's second half stays in flight.
    gate, _ = gate_write(afp, block=(b"4567",))

    # 甲: [0,4) already on disk, [4,8) still in flight.
    first = await store.submit(
        b"0123", 0, source="jia", base_version="vol-1",
    )
    second = await store.submit(
        b"4567", 4, source="jia", base_version="vol-1",
    )
    await first
    assert first.state == ACTIVE
    assert second.state == WRITING

    # 乙: two pieces; [6,10) disagrees with 甲 at bytes [6,8), [10,13) is clean.
    disputed_piece = await store.submit(
        b"BBBB", 6, source="yi", base_version="vol-1",
    )
    clean_piece = await store.submit(
        b"ccc", 10, source="yi", base_version="vol-1",
    )
    tail = await store.submit(
        b"ddd", 13, source="bing", base_version="vol-1",
    )

    # Byte-accurate dispute: only [6,8) is contested.
    assert store._disputed == ((6, 8),)

    # 乙 withdraws the contested piece while 甲's write is still in flight;
    # the other piece 乙 handed in stays valid.
    await disputed_piece.revoke()
    assert disputed_piece.state == REVOKED
    assert clean_piece.state in (WRITING, ACTIVE)
    assert store._disputed == ()

    gate.set()
    await asyncio.gather(second, clean_piece, tail)

    # [8,10) has no admitted material now: sealing must report the gap.
    with pytest.raises(CoverageError) as exc_info:
        await store.seal()
    assert exc_info.value.missing == ((8, 10),)
    assert exc_info.value.base_versions == ("vol-1",)

    patch = await store.submit(
        b"ee", 8, source="jia", base_version="vol-1",
    )
    await patch

    revision = await store.seal()
    assert revision.length == 16
    assert revision.readable_ranges() == ((0, 16),)
    assert await store.borrow().read() == (
        b"0123" + b"4567" + b"ee" + b"ccc" + b"ddd"
    )


async def test_identical_bytes_from_another_base_revision_do_not_count(
    store_maker,
):
    store = await store_maker(4)
    await (await store.submit(
        b"ab", 0, source="node-a", base_version="vol-1",
    ))
    await (await store.submit(
        b"cd", 2, source="node-b", base_version="vol-2",
    ))

    with pytest.raises(CoverageError) as exc_info:
        await store.seal()
    error = exc_info.value
    assert error.base_versions == ("vol-1", "vol-2")
    # A lucky byte match from another volume base cannot fill vol-1's gap.
    assert (2, 4) in error.missing

    with pytest.raises(CoverageError) as exc_info:
        await store.seal(base_version="vol-1")
    assert exc_info.value.missing == ((2, 4),)

    await (await store.submit(
        b"cd", 2, source="node-c", base_version="vol-1",
    ))
    revision = await store.seal(base_version="vol-1")
    assert revision.base_version == "vol-1"


async def test_published_segments_cannot_be_revoked(store_maker):
    store = await store_maker(4)
    handle = await store.submit(
        b"abcd", 0, source="node-a", base_version="vol-1",
    )
    await handle
    await store.seal()

    with pytest.raises(PublishedError):
        await handle.revoke()


async def test_borrowers_keep_their_starting_revision_without_file_copy(
    store_maker,
):
    store = await store_maker(16)
    original = bytes(range(16))
    await (await store.submit(
        original, 0, source="node-a", base_version="vol-1",
    ))
    v1 = await store.seal()
    data_path = store._aio_file.name
    size_after_v1 = os.stat(data_path).st_size

    old_borrower = store.borrow()
    assert old_borrower.version == v1.version

    # A post-publication correction can only form a new lending revision.
    replacement = b"ZZ" + original[2:]
    await (await store.submit(
        b"ZZ", 0, source="node-a", base_version="vol-1",
    ))
    v2 = await store.seal()
    assert v2.version == 2

    size_after_v2 = os.stat(data_path).st_size
    # Only the 2-byte replacement extent was allocated: no 16-byte copy.
    assert size_after_v2 - size_after_v1 == 2

    assert await old_borrower.read() == original
    new_borrower = store.borrow()
    assert await new_borrower.read() == replacement
    assert new_borrower.version == 2
    await old_borrower.close()
    await new_borrower.close()

    # Sealed physical extents remain untouched on disk.
    v1_evidence = v1.evidence(0)
    afp = store._aio_file
    on_disk = await afp.read_bytes(
        v1_evidence.length, v1_evidence.physical_start,
    )
    assert on_disk == original


async def test_sealed_bytes_are_stable_under_new_writes(store_maker):
    store = await store_maker(8)
    await (await store.submit(
        b"11111111", 0, source="node-a", base_version="vol-1",
    ))
    await store.seal()
    snapshot = store.borrow()

    await (await store.submit(
        b"22222222", 0, source="node-a", base_version="vol-1",
    ))
    await store.seal()

    assert await snapshot.read(4, 0) == b"1111"
    assert await snapshot.read(4, 4) == b"1111"
    await snapshot.close()


async def test_read_holes_and_disputed_bytes(store_maker):
    store = await store_maker(8)
    await (await store.submit(
        b"ab", 0, source="node-a", base_version="vol-1",
    ))

    assert store.readable_ranges() == ((0, 2),)
    assert await store.read_bytes(2, 0) == b"ab"
    with pytest.raises(UnreadableRangeError):
        await store.read_bytes(4, 0)
    with pytest.raises(UnreadableRangeError):
        await store.read_bytes(1, 2)

    await store.submit(
        b"XX", 1, source="node-b", base_version="vol-1",
    )
    await asyncio.sleep(0)
    with pytest.raises(UnreadableRangeError):
        store.evidence(1)
    assert store.evidence(0).source == "node-a"


async def test_seal_fsyncs_after_every_real_write(store_maker):
    store = await store_maker(4)
    afp = store._aio_file
    gate = asyncio.Event()
    original_write = afp.write_bytes
    original_fsync = afp.fsync
    events = []

    async def counting_write(data: bytes, offset: int = 0) -> int:
        await gate.wait()
        result = await original_write(data, offset)
        events.append(("write", offset))
        return result

    async def counting_fsync() -> None:
        events.append(("fsync", None))
        await original_fsync()

    afp.write_bytes = counting_write
    afp.fsync = counting_fsync

    await store.submit(
        b"abcd", 0, source="node-a", base_version="vol-1",
    )
    seal_task = asyncio.ensure_future(store.seal())
    await asyncio.sleep(0.05)
    assert not seal_task.done()
    assert ("fsync", None) not in events

    gate.set()
    revision = await seal_task
    assert events == [("write", 4), ("fsync", None)]
    assert revision.root


async def test_reopened_store_keeps_revisions_and_evidence(
    store_maker, aio_file_maker, tmp_path,
):
    path = str(tmp_path / "pool.bin")
    afp = await aio_file_maker(path, "w+b")
    store = SegmentStore(afp, 8)
    await store.open()
    await (await store.submit(
        b"abcdefgh", 0, source="node-a", base_version="vol-1",
    ))
    revision = await store.seal()
    await store.close()
    await afp.close()

    reopened_afp = await aio_file_maker(path, "r+b")
    reopened = SegmentStore(reopened_afp, 8)
    await reopened.open()

    assert len(reopened.versions) == 1
    assert reopened.versions[0].root == revision.root
    borrower = reopened.borrow()
    assert await borrower.read() == b"abcdefgh"
    assert borrower.evidence(2).source == "node-a"
    await borrower.close()
    await reopened.close()
    await reopened_afp.close()
    assert os.path.exists(path + SegmentStore.SIDECAR_SUFFIX)


async def test_revoked_extent_space_is_reused(store_maker):
    store = await store_maker(16)
    handle = await store.submit(
        b"abc", 0, source="node-a", base_version="vol-1",
    )
    await handle
    physical = store._segments[handle.segment_id].physical_start
    await handle.revoke()

    reused = await store.submit(
        b"xyz", 0, source="node-b", base_version="vol-1",
    )
    await reused
    assert (
        store._segments[reused.segment_id].physical_start == physical
    )


async def test_rejects_outsider_and_nonbinary_store(aio_file_maker, tmp_path):
    path = str(tmp_path / "pool.bin")
    text_afp = await aio_file_maker(path, "w")
    with pytest.raises(ValueError):
        SegmentStore(text_afp, 4)

    bin_afp = await aio_file_maker(path + "2", "w+b")
    store = SegmentStore(bin_afp, 4)
    await store.open()
    with pytest.raises(ValueError):
        await store.submit(b"12345", 0, source="x", base_version="v")
    with pytest.raises(ValueError):
        await store.submit(b"12", 3, source="x", base_version="v")
