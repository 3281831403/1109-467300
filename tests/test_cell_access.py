"""
Regression tests for indexed cell access at the 2**31 DOUB boundary.

These tests build the exact evidence protocol from GSB1109-PERSONAL-41876:

* an X231 record with n == 2**31 DOUB elements whose second same-keyword
  header carries low count 0, represented as an equivalent local sparse
  file (16 GiB apparent, a few real blocks);
* element 0, the two cells around a group junction (both the first
  junction and the junction before the last partial group), and the last
  element;
* a later ordinary record with the same keyword but a distinct
  occurrence;
* corruption of only the last group's tail marker (set to the full
  group byte length 8000), which must reject that group's cells while
  earlier complete groups and the second occurrence keep answering;
* the neighboring lengths 2**31 - 1 (single signed header) and
  2**31 + 1 (high -1 combined with low 1);
* an on-demand ``read_at`` byte source that supplies real bytes only at
  requested positions.

No test ever allocates the billions of elements.
"""

import io
import os
import struct
from operator import itemgetter
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import resfo
import resfo._unformatted.write as uwrite
from resfo._unformatted.common import X231_SCALE, join_x231_length, split_x231_length

KEYWORD = "WELLDOUB"
KEY_BYTES = KEYWORD.encode("ascii")

SCALE = 1 << 31
N = SCALE
ITEM_BYTES = 8
GROUP_CAP = 1000
FULL_GROUPS = N // GROUP_CAP
LAST_GROUP = FULL_GROUPS
LAST_COUNT = N % GROUP_CAP
FULL_MARKER_BYTES = GROUP_CAP * ITEM_BYTES
LAST_MARKER_BYTES = LAST_COUNT * ITEM_BYTES
HEADER_RECORD_BYTES = 24
DATA_START = 2 * HEADER_RECORD_BYTES

INDEX_FIRST = 0
INDEX_JUNCTION_A_BEFORE = GROUP_CAP - 1
INDEX_JUNCTION_A_AFTER = GROUP_CAP
INDEX_JUNCTION_LAST_BEFORE = FULL_GROUPS * GROUP_CAP - 1
INDEX_JUNCTION_LAST_AFTER = FULL_GROUPS * GROUP_CAP
INDEX_LAST = N - 1

BIG_INDICES = [
    INDEX_FIRST,
    INDEX_JUNCTION_A_BEFORE,
    INDEX_JUNCTION_A_AFTER,
    INDEX_JUNCTION_LAST_BEFORE,
    INDEX_JUNCTION_LAST_AFTER,
    INDEX_LAST,
]
TRAILING_VALUES = [10.5, 20.5, 30.5, 40.5]


def marker(value: int) -> bytes:
    return value.to_bytes(4, byteorder="big", signed=True)


def header_record(keyword: bytes, count: int, type_word: bytes) -> bytes:
    return (
        marker(16)
        + keyword
        + count.to_bytes(4, byteorder="big", signed=True)
        + type_word
        + marker(16)
    )


def big_header_blob() -> bytes:
    return header_record(KEY_BYTES, -1, b"X231") + header_record(KEY_BYTES, 0, b"DOUB")


def trailing_blob() -> bytes:
    data = b"".join(struct.pack(">d", value) for value in TRAILING_VALUES)
    return (
        header_record(KEY_BYTES, len(TRAILING_VALUES), b"DOUB")
        + marker(len(data))
        + data
        + marker(len(data))
    )


def data_section_size() -> int:
    return FULL_GROUPS * (8 + FULL_MARKER_BYTES) + (8 + LAST_MARKER_BYTES)


def trailing_offset() -> int:
    return DATA_START + data_section_size()


def total_size() -> int:
    return trailing_offset() + len(trailing_blob())


def geometry(index: int) -> tuple[int, int, int, int]:
    """Independent group/offset arithmetic for the big record."""
    group = index // GROUP_CAP
    within = index - group * GROUP_CAP
    count_in_group = min(GROUP_CAP, N - group * GROUP_CAP)
    data_bytes = count_in_group * ITEM_BYTES
    head = DATA_START + group * (GROUP_CAP * ITEM_BYTES + 8)
    data = head + 4
    tail = data + data_bytes
    element = data + within * ITEM_BYTES
    return group, head, element, tail


def index_value(index: int) -> float:
    return float(index)


class ExtentByteSource:
    """read_at source backed only by the explicitly written extents."""

    def __init__(self, extents: list[tuple[int, bytes]], virtual_size: int) -> None:
        self._extents = sorted(extents, key=itemgetter(0))
        self._virtual_size = virtual_size
        self.bytes_served = 0
        self.max_read = 0
        self.read_count = 0

    def read_at(self, offset: int, size: int) -> bytes:
        self.read_count += 1
        if offset >= self._virtual_size:
            return b""
        size = min(size, self._virtual_size - offset)
        self.bytes_served += size
        self.max_read = max(self.max_read, size)
        out = bytearray(size)
        end = offset + size
        for start, data in self._extents:
            extent_end = start + len(data)
            if extent_end <= offset or start >= end:
                continue
            overlap_start = max(start, offset)
            overlap_end = min(extent_end, end)
            out[overlap_start - offset : overlap_end - offset] = data[
                overlap_start - start : overlap_end - start
            ]
        return bytes(out)


def build_evidence_file(
    path: Path, *, corrupt_last_tail: bool = False
) -> dict[str, int]:
    """Write the sparse evidence file with real bytes only at evidenced
    headers, touched group markers and queried cells."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(total_size())

        def pwrite(offset: int, data: bytes) -> None:
            handle.seek(offset)
            assert handle.write(data) == len(data)

        pwrite(0, big_header_blob())

        written_groups: set[int] = set()
        for index in BIG_INDICES:
            group, head, element, tail = geometry(index)
            count_in_group = min(GROUP_CAP, N - group * GROUP_CAP)
            group_data_bytes = count_in_group * ITEM_BYTES
            if group not in written_groups:
                pwrite(head, marker(group_data_bytes))
                pwrite(tail, marker(group_data_bytes))
                written_groups.add(group)
            pwrite(element, struct.pack(">d", index_value(index)))

        pwrite(trailing_offset(), trailing_blob())

        last_tail = geometry(INDEX_LAST)[3]
        if corrupt_last_tail:
            pwrite(last_tail, marker(FULL_MARKER_BYTES))

    stat = os.stat(path)
    return {
        "apparent_size": total_size(),
        "allocated_bytes": stat.st_blocks * 512,
        "last_tail_offset": geometry(INDEX_LAST)[3],
    }


def build_extent_source() -> ExtentByteSource:
    extents: list[tuple[int, bytes]] = [(0, big_header_blob())]
    written_groups: set[int] = set()
    for index in BIG_INDICES:
        group, head, element, tail = geometry(index)
        count_in_group = min(GROUP_CAP, N - group * GROUP_CAP)
        group_data_bytes = count_in_group * ITEM_BYTES
        if group not in written_groups:
            extents.extend(
                [
                    (head, marker(group_data_bytes)),
                    (tail, marker(group_data_bytes)),
                ]
            )
            written_groups.add(group)
        extents.append((element, struct.pack(">d", index_value(index))))
    extents.append((trailing_offset(), trailing_blob()))
    return ExtentByteSource(extents, total_size())


def raw_bytes_at(path: Path, offset: int, size: int) -> bytes:
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read(size)
    assert len(data) == size
    return data


# ---------------------------------------------------------------------------
# Boundary length recognition
# ---------------------------------------------------------------------------


def test_x231_length_helpers_boundaries() -> None:
    assert X231_SCALE == 1 << 31
    assert split_x231_length(SCALE - 1) is None
    assert split_x231_length(SCALE) == (-1, 0)
    assert split_x231_length(SCALE + 1) == (-1, 1)
    assert split_x231_length(5_000_000_000) == (-2, 705_032_704)
    assert join_x231_length(-1, 0) == SCALE
    assert join_x231_length(-1, 1) == SCALE + 1
    assert join_x231_length(-2, 705_032_704) == 5_000_000_000


@pytest.mark.parametrize(
    ("buffer_bytes", "expected_length", "expected_type"),
    [
        (
            marker(16)
            + KEY_BYTES
            + (SCALE - 1).to_bytes(4, "big", signed=True)
            + b"DOUB"
            + marker(16),
            SCALE - 1,
            b"DOUB",
        ),
        (big_header_blob(), SCALE, b"DOUB"),
        (
            header_record(KEY_BYTES, -1, b"X231")
            + header_record(KEY_BYTES, 1, b"DOUB"),
            SCALE + 1,
            b"DOUB",
        ),
    ],
    ids=["2^31-1-single-header", "2^31-x231-low-zero", "2^31+1-two-counts"],
)
def test_boundary_lengths_parse(
    buffer_bytes: bytes, expected_length: int, expected_type: bytes
) -> None:
    entries = list(resfo.lazy_read(io.BytesIO(buffer_bytes), resfo.Format.UNFORMATTED))
    assert len(entries) == 1
    entry = entries[0]
    assert entry.read_keyword() == KEYWORD
    assert entry.read_type() == expected_type
    assert entry.read_length() == expected_length


def test_writer_boundary_header_bytes() -> None:
    buf = io.BytesIO()
    uwrite.write_array_header(buf, KEYWORD, b"DOUB", SCALE)
    assert buf.getvalue() == big_header_blob()
    assert buf.getvalue()[12:16] == (-1).to_bytes(4, "big", signed=True)
    assert buf.getvalue()[36:40] == (0).to_bytes(4, "big", signed=True)

    buf = io.BytesIO()
    uwrite.write_array_header(buf, KEYWORD, b"DOUB", SCALE - 1)
    assert buf.getvalue() == (
        marker(16)
        + KEY_BYTES
        + (SCALE - 1).to_bytes(4, "big", signed=True)
        + b"DOUB"
        + marker(16)
    )


# ---------------------------------------------------------------------------
# Sparse file cell protocol
# ---------------------------------------------------------------------------


def test_sparse_x231_record_cell_queries(tmp_path: Path) -> None:
    fixture = tmp_path / "wellsite_x231.unrst"
    info = build_evidence_file(fixture)

    # The file is 16 GiB apparent but only a few blocks are real.
    assert info["apparent_size"] == total_size() > 1 << 34
    assert info["allocated_bytes"] < 1 << 20

    with resfo.CellInspector(fixture) as inspector:
        records = inspector.records()
        assert [(kw, occ) for kw, occ, _ in records] == [(KEYWORD, 0), (KEYWORD, 1)]
        big_entry = records[0][2]
        trailing_entry = records[1][2]
        assert big_entry.read_length() == SCALE
        assert big_entry.read_type() == b"DOUB"
        assert trailing_entry.read_length() == len(TRAILING_VALUES)
        assert big_entry.start != trailing_entry.start

        for index in BIG_INDICES:
            result = inspector.query(KEYWORD, index, occurrence=0)
            group, head, element, tail = geometry(index)
            assert result.ok, result.error
            assert result.occurrence == 0
            assert result.index == index
            assert result.value == index_value(index)
            assert result.group == group
            assert result.element_offset == element
            assert result.group_head_offset == head
            assert result.group_tail_offset == tail
            assert (
                result.expected_marker
                == min(GROUP_CAP, N - group * GROUP_CAP) * ITEM_BYTES
            )
            assert result.head_marker == result.expected_marker
            assert result.tail_marker == result.expected_marker
            # Independent verification straight from the real bytes.
            raw = raw_bytes_at(fixture, element, ITEM_BYTES)
            assert raw == result.raw_bytes
            assert struct.unpack(">d", raw)[0] == index_value(index)
            assert (
                int.from_bytes(raw_bytes_at(fixture, head, 4), "big", signed=True)
                == result.expected_marker
            )
            assert (
                int.from_bytes(raw_bytes_at(fixture, tail, 4), "big", signed=True)
                == result.expected_marker
            )

        trailing = inspector.query_many([(KEYWORD, i, 1) for i in range(4)])
        assert [r.value for r in trailing] == TRAILING_VALUES
        assert all(r.occurrence == 1 and r.ok for r in trailing)
        for i, result in enumerate(trailing):
            record_data_start = trailing_offset() + HEADER_RECORD_BYTES
            expected_element = record_data_start + 4 + i * ITEM_BYTES
            assert result.element_offset == expected_element
            assert (
                struct.unpack(
                    ">d", raw_bytes_at(fixture, expected_element, ITEM_BYTES)
                )[0]
                == TRAILING_VALUES[i]
            )

        # The entry-level method used together with lazy_read-style entries.
        direct = big_entry.read_cell(INDEX_LAST)
        assert direct.ok and direct.value == index_value(INDEX_LAST)
        assert direct.as_dict()["element_offset"] == geometry(INDEX_LAST)[2]

    # One-shot top level entry opens and closes the source itself.
    one_shot = resfo.read_cell(fixture, KEYWORD, INDEX_FIRST)
    assert one_shot.ok and one_shot.value == 0.0
    assert resfo.get_cell(fixture, KEYWORD, INDEX_LAST).value == index_value(INDEX_LAST)


def test_lazy_read_iteration_and_old_array_path_still_work(tmp_path: Path) -> None:
    fixture = tmp_path / "iter.unrst"
    build_evidence_file(fixture)

    occurrences: dict[str, int] = {}
    saw_big_cells = False
    for arr in resfo.lazy_read(fixture, resfo.Format.UNFORMATTED):
        keyword = arr.read_keyword()
        occurrence = occurrences.get(keyword, 0)
        occurrences[keyword] = occurrence + 1
        if occurrence == 0:
            # Interleaving indexed reads with generator advancement must
            # not disturb parsing of the following record.
            first = arr.read_cell(INDEX_FIRST)
            last = arr.read_cell(INDEX_LAST)
            assert first.ok and first.value == 0.0
            assert last.ok and last.value == index_value(INDEX_LAST)
            saw_big_cells = True
        else:
            # The old whole-array reading path keeps its results.
            array = arr.read_array()
            assert array.dtype == np.dtype(">f8")
            assert array.tolist() == TRAILING_VALUES
    assert saw_big_cells
    assert occurrences == {KEYWORD: 2}


def test_corrupted_last_group_tail_only_rejects_last_group(tmp_path: Path) -> None:
    fixture = tmp_path / "corrupt.unrst"
    info = build_evidence_file(fixture, corrupt_last_tail=True)
    last_tail = info["last_tail_offset"]

    # The mutation is exactly the last group tail marker -> full length.
    assert (
        int.from_bytes(raw_bytes_at(fixture, last_tail, 4), "big", signed=True)
        == FULL_MARKER_BYTES
    )

    with resfo.CellInspector(fixture) as inspector:
        for index in (INDEX_JUNCTION_LAST_AFTER, INDEX_LAST):
            result = inspector.query(KEYWORD, index, occurrence=0)
            assert not result.ok
            assert result.value is None
            assert result.error is not None
            assert "marker validation" in result.error
            assert result.group == LAST_GROUP
            assert result.expected_marker == LAST_MARKER_BYTES
            assert result.head_marker == LAST_MARKER_BYTES
            assert result.tail_marker == FULL_MARKER_BYTES
            assert result.group_tail_offset == last_tail
            # Failure evidence is still cross-checkable in real bytes.
            assert (
                int.from_bytes(
                    raw_bytes_at(fixture, result.group_tail_offset, 4),
                    "big",
                    signed=True,
                )
                == FULL_MARKER_BYTES
            )
            assert (
                int.from_bytes(
                    raw_bytes_at(fixture, result.group_head_offset, 4),
                    "big",
                    signed=True,
                )
                == LAST_MARKER_BYTES
            )

        # The boundary cell in the preceding complete group is independent.
        earlier = inspector.query(KEYWORD, INDEX_JUNCTION_LAST_BEFORE)
        assert earlier.ok and earlier.value == index_value(INDEX_JUNCTION_LAST_BEFORE)
        assert earlier.group == LAST_GROUP - 1

        # First groups and the second same-keyword occurrence are untouched.
        for index in (INDEX_FIRST, INDEX_JUNCTION_A_BEFORE, INDEX_JUNCTION_A_AFTER):
            result = inspector.query(KEYWORD, index)
            assert result.ok, result.error
            assert result.value == index_value(index)

        trailing = inspector.query_many([(KEYWORD, i, 1) for i in range(4)])
        assert all(
            r.ok and r.value == v
            for r, v in zip(trailing, TRAILING_VALUES, strict=True)
        )


def test_on_demand_read_at_byte_source() -> None:
    source = build_extent_source()
    with resfo.CellInspector(source) as inspector:
        results = inspector.query_many(
            [(KEYWORD, index, 0) for index in BIG_INDICES]
            + [(KEYWORD, i, 1) for i in range(4)]
        )
        big = results[: len(BIG_INDICES)]
        trailing = results[len(BIG_INDICES) :]

    for index, result in zip(BIG_INDICES, big, strict=True):
        assert result.ok, result.error
        assert result.value == index_value(index)
        _group, head, element, tail = geometry(index)
        assert result.element_offset == element
        assert result.raw_bytes == struct.pack(">d", index_value(index))
    assert [r.value for r in trailing] == TRAILING_VALUES

    # Only the header/evidenced extents were ever requested; no read is
    # anywhere near the 16 GiB array size.
    assert source.read_count > 0
    assert source.max_read <= 24
    assert source.bytes_served < 64 * 1024
    assert inspector.bytes_served == source.bytes_served

    # The one-shot entry accepts the same lazy byte object directly.
    one = resfo.read_cell(build_extent_source(), KEYWORD, INDEX_JUNCTION_A_AFTER)
    assert one.ok and one.value == 1000.0


def test_cell_query_out_of_range_raises() -> None:
    buf = io.BytesIO()
    resfo.write(buf, [("SMALLDB1", np.arange(3, dtype=np.float64))])
    buf.seek(0)
    with resfo.CellInspector(buf) as inspector:
        assert inspector.query("SMALLDB1", 0).ok
        with pytest.raises(IndexError, match="out of range"):
            inspector.query("SMALLDB1", 3)
        with pytest.raises(IndexError, match="out of range"):
            inspector.query("SMALLDB1", -1)
        with pytest.raises(KeyError, match="not found"):
            inspector.query("MISSING00", 0)
        with pytest.raises(IndexError, match="occurrence"):
            inspector.query("SMALLDB1", 0, occurrence=1)


def test_cell_result_dict_is_reportable(tmp_path: Path) -> None:
    fixture = tmp_path / "dict.unrst"
    build_evidence_file(fixture)
    result = resfo.read_cell(fixture, KEYWORD, INDEX_FIRST)
    report: dict[str, Any] = result.as_dict()
    assert report["keyword"] == KEYWORD
    assert report["occurrence"] == 0
    assert report["index"] == 0
    assert report["ok"] is True
    assert report["value"] == 0.0
    assert report["element_offset"] == 52
    assert report["raw_bytes_hex"] == "00" * 8
    assert report["type"] == "DOUB"
    assert report["tail_marker"] == FULL_MARKER_BYTES
