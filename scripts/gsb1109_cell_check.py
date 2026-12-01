#!/usr/bin/env python3
"""
GSB1109-PERSONAL-41876 清点机 (cell tally machine) evidence runner.

This script exercises the lazy cell-entry added to ``resfo`` for the
``2**31`` DOUB boundary scenario described in the task:

1. Builds an *equivalent local sparse file* containing one X231 record
   with ``n = 2**31`` DOUB elements -- the X231 header carries high
   count ``-1`` and the second header of the same keyword carries low
   count ``0`` -- plus a later ordinary record with the same keyword
   but a different occurrence.  Only the bytes of the headers and of
   the touched groups/cells are written; the file is ~16 GiB apparent
   but consumes only a few filesystem blocks.
2. Queries element 0, the two cells on one group junction (both the
   first junction and the junction in front of the last partial
   group), and the last element, plus cells of the later same-keyword
   record, through ``resfo.read_cell`` / ``resfo.CellInspector``.
3. Re-checks every successful result against the real bytes at the
   reported byte positions (independent ``struct`` decode).
4. Rebuilds the same evidence as an on-demand ``read_at`` object that
   supplies real bytes only at requested positions and counts how few
   bytes had to be served.
5. Mutates *only* the last group's tail marker to the full-group byte
   length (8000) and confirms that every cell inside that group returns
   a group validation failure, while cells in earlier complete groups
   and the second keyword occurrence still answer independently.
6. Checks the neighboring lengths: ``2**31 - 1`` still uses one
   representable signed header; ``2**31 + 1`` combines high ``-1``
   with low ``1``.

Usage:

    .venv/bin/python scripts/gsb1109_cell_check.py [--workdir DIR]

Exit code 0 means every evidence check passed.  A JSON report is
written to ``<workdir>/cell_report.json``.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import struct
import sys
import tempfile
import traceback
from operator import itemgetter
from pathlib import Path
from typing import Any, Optional

# Allow running from a source checkout without an installed resfo.
_SRC = Path(__file__).resolve().parents[1] / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import resfo  # noqa: E402
import resfo._unformatted.write as uwrite  # noqa: E402
from resfo._unformatted.common import X231_SCALE, group_len, item_size  # noqa: E402

KEYWORD = "WELLDOUB"
KEY_BYTES = KEYWORD.encode("ascii")
assert len(KEY_BYTES) == 8

SCALE = 1 << 31
N = SCALE  # 2**31 DOUB elements
ITEM_BYTES = 8  # DOUB
GROUP_CAP = 1000  # resfo group_len for numerical types
FULL_GROUPS = N // GROUP_CAP  # 2_147_483 full groups
LAST_GROUP = FULL_GROUPS  # index of the partial last group
LAST_COUNT = N % GROUP_CAP  # 648
FULL_MARKER_BYTES = GROUP_CAP * ITEM_BYTES  # 8000
LAST_MARKER_BYTES = LAST_COUNT * ITEM_BYTES  # 5184
HEADER_RECORD_BYTES = 24  # 4 marker + 8 keyword + 4 count + 4 type + 4 marker
DATA_START = 2 * HEADER_RECORD_BYTES  # offset of the first group head marker

# Query indices mandated by the protocol.
INDEX_FIRST = 0
INDEX_JUNCTION_A_BEFORE = GROUP_CAP - 1  # 999, last cell of group 0
INDEX_JUNCTION_A_AFTER = GROUP_CAP  # 1000, first cell of group 1
INDEX_JUNCTION_LAST_BEFORE = FULL_GROUPS * GROUP_CAP - 1  # 2_147_482_999
INDEX_JUNCTION_LAST_AFTER = FULL_GROUPS * GROUP_CAP  # 2_147_483_000 (last group first)
INDEX_LAST = N - 1  # 2_147_483_647

TRAILING_VALUES = [10.5, 20.5, 30.5, 40.5]


class Report:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.failures = 0

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(
            f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else "")
        )
        if not ok:
            self.failures += 1
        return ok

    def expect(self, name: str, actual: Any, expected: Any) -> bool:
        ok = actual == expected
        self.check(name, ok, f"actual={actual!r} expected={expected!r}")
        return ok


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


def doub_bytes(value: float) -> bytes:
    return struct.pack(">d", value)


def index_value(index: int) -> float:
    # Every integer up to 2**53 is exactly representable as float64,
    # so the index itself is a lossless, independently checkable value.
    return float(index)


def cell_offset(index: int) -> tuple[int, int, int, int]:
    """Return (group, group_head_offset, element_offset, tail_offset)
    using the independent literal geometry."""
    group = index // GROUP_CAP
    within = index - group * GROUP_CAP
    count_in_group = min(GROUP_CAP, N - group * GROUP_CAP)
    data_bytes = count_in_group * ITEM_BYTES
    head = DATA_START + group * (GROUP_CAP * ITEM_BYTES + 8)
    data = head + 4
    tail = data + data_bytes
    element = data + within * ITEM_BYTES
    return group, head, element, tail


def big_record_header_blob() -> bytes:
    return header_record(KEY_BYTES, -1, b"X231") + header_record(KEY_BYTES, 0, b"DOUB")


def trailing_record_blob() -> bytes:
    data = b"".join(doub_bytes(v) for v in TRAILING_VALUES)
    return (
        header_record(KEY_BYTES, len(TRAILING_VALUES), b"DOUB")
        + marker(len(data))
        + data
        + marker(len(data))
    )


def data_section_size() -> int:
    full_section = FULL_GROUPS * (8 + FULL_MARKER_BYTES)
    last_section = 8 + LAST_MARKER_BYTES
    return full_section + last_section


def trailing_record_offset() -> int:
    return DATA_START + data_section_size()


def fixture_total_size() -> int:
    return trailing_record_offset() + len(trailing_record_blob())


# ---------------------------------------------------------------------------
# Sparse file fixture
# ---------------------------------------------------------------------------


def build_sparse_fixture(path: Path) -> dict[str, int]:
    """Create the sparse evidence file, writing only evidenced extents."""
    total = fixture_total_size()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(total)

        def pwrite(offset: int, data: bytes) -> None:
            handle.seek(offset)
            written = handle.write(data)
            if written != len(data):
                raise OSError(f"short write at {offset}: {written}/{len(data)}")

        # Both X231 headers (48 bytes, contiguous).
        pwrite(0, big_record_header_blob())

        # Extents for every touched group: head marker, queried cells,
        # tail marker.  Untouched groups stay holes (read as zero by
        # the OS) and are never inspected by the lazy entry.
        touched_indices = [
            INDEX_FIRST,
            INDEX_JUNCTION_A_BEFORE,
            INDEX_JUNCTION_A_AFTER,
            INDEX_JUNCTION_LAST_BEFORE,
            INDEX_JUNCTION_LAST_AFTER,
            INDEX_LAST,
        ]
        written_groups: set[int] = set()
        for index in touched_indices:
            group, head, element, tail = cell_offset(index)
            count_in_group = min(GROUP_CAP, N - group * GROUP_CAP)
            group_data_bytes = count_in_group * ITEM_BYTES
            if group not in written_groups:
                pwrite(head, marker(group_data_bytes))
                pwrite(tail, marker(group_data_bytes))
                written_groups.add(group)
            pwrite(element, doub_bytes(index_value(index)))

        # The trailing ordinary record with the same keyword.
        pwrite(trailing_record_offset(), trailing_record_blob())

    stat = os.stat(path)
    return {
        "apparent_size": total,
        "allocated_blocks": stat.st_blocks,
        "allocated_bytes": stat.st_blocks * 512,
        "touched_groups": len(written_groups),
    }


def raw_read(path: Path, offset: int, size: int) -> bytes:
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read(size)
    if len(data) != size:
        raise OSError(f"short raw read at {offset}: {len(data)}/{size}")
    return data


# ---------------------------------------------------------------------------
# On-demand byte-source object (real bytes only at requested positions)
# ---------------------------------------------------------------------------


class ExtentByteSource:
    """
    A virtual file assembled only from explicitly provided extents.

    Reads outside an extent return zero bytes (holes); reads at or
    beyond the virtual end return empty bytes like a real file.  It
    records the largest read size and total payload served, proving the
    query path never expands the array.
    """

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


def build_extent_source() -> ExtentByteSource:
    extents: list[tuple[int, bytes]] = [(0, big_record_header_blob())]
    touched_indices = [
        INDEX_FIRST,
        INDEX_JUNCTION_A_BEFORE,
        INDEX_JUNCTION_A_AFTER,
        INDEX_JUNCTION_LAST_BEFORE,
        INDEX_JUNCTION_LAST_AFTER,
        INDEX_LAST,
    ]
    written_groups: set[int] = set()
    for index in touched_indices:
        group, head, element, tail = cell_offset(index)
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
        extents.append((element, doub_bytes(index_value(index))))
    extents.append((trailing_record_offset(), trailing_record_blob()))
    return ExtentByteSource(extents, fixture_total_size())


def trailing_cell_geometry(index: int) -> tuple[int, int, int, int, float]:
    """Independent geometry/value for cell ``index`` of the small
    trailing same-keyword record (its own 24-byte header + one group
    holding 4 DOUB values)."""
    record_data_start = trailing_record_offset() + HEADER_RECORD_BYTES
    head = record_data_start
    element = head + 4 + index * ITEM_BYTES
    tail = head + 4 + len(TRAILING_VALUES) * ITEM_BYTES
    return 0, head, element, tail, TRAILING_VALUES[index]


# ---------------------------------------------------------------------------
# Verification helpers
# ---------------------------------------------------------------------------

QUERY_INDICES = [
    ("element 0", INDEX_FIRST),
    ("junction A before (999)", INDEX_JUNCTION_A_BEFORE),
    ("junction A after (1000)", INDEX_JUNCTION_A_AFTER),
    ("junction near last before", INDEX_JUNCTION_LAST_BEFORE),
    ("junction near last after", INDEX_JUNCTION_LAST_AFTER),
    ("last element", INDEX_LAST),
]


def verify_ok_result(
    report: Report,
    path: Optional[Path],
    result: resfo.CellResult,
    label: str,
    geometry: Optional[tuple[int, int, int, int]] = None,
    expected: Optional[float] = None,
) -> bool:
    ok = True
    ok &= report.check(
        f"{label}: {result.keyword} occ={result.occurrence} idx={result.index} "
        "verified",
        result.ok and result.error is None and result.value is not None,
        f"value={result.value!r} group={result.group}",
    )
    if geometry is None:
        geometry = cell_offset(result.index)
    if expected is None:
        expected = index_value(result.index)
    expected_group, expected_head, expected_element, expected_tail = geometry
    ok &= report.expect(f"{label}: group arithmetic", result.group, expected_group)
    ok &= report.expect(
        f"{label}: element byte offset", result.element_offset, expected_element
    )
    ok &= report.expect(
        f"{label}: head offset", result.group_head_offset, expected_head
    )
    ok &= report.expect(
        f"{label}: tail offset", result.group_tail_offset, expected_tail
    )
    ok &= report.expect(f"{label}: decoded value", result.value, expected)
    if path is not None:
        raw = raw_read(path, result.element_offset, ITEM_BYTES)
        ok &= report.check(
            f"{label}: raw bytes at {result.element_offset} match result.raw_bytes",
            raw == result.raw_bytes,
            f"raw={raw.hex()} result={result.raw_bytes.hex() if result.raw_bytes else None}",
        )
        raw_value = struct.unpack(">d", raw)[0]
        ok &= report.check(
            f"{label}: independent struct decode at byte position",
            raw_value == expected,
            f"struct.unpack='>d' -> {raw_value!r}",
        )
        raw_head = int.from_bytes(
            raw_read(path, result.group_head_offset, 4), "big", signed=True
        )
        raw_tail = int.from_bytes(
            raw_read(path, result.group_tail_offset, 4), "big", signed=True
        )
        ok &= report.expect(
            f"{label}: real head marker", raw_head, result.expected_marker
        )
        ok &= report.expect(
            f"{label}: real tail marker", raw_tail, result.expected_marker
        )
    return ok


def run_pristine_file_round(report: Report, fixture: Path) -> dict[str, Any]:
    report.check(
        "resfo constants match protocol geometry",
        X231_SCALE == SCALE
        and group_len(b"DOUB") == GROUP_CAP
        and item_size(b"DOUB") == ITEM_BYTES,
    )

    with resfo.CellInspector(fixture) as inspector:
        records = inspector.records()
        report.check(
            "two records parsed",
            len(records) == 2,
            f"records={[(kw, occ, e.read_length()) for kw, occ, e in records]}",
        )
        if len(records) == 2:
            kw0, occ0, entry0 = records[0]
            kw1, occ1, entry1 = records[1]
            report.check(
                "first record is X231 n=2**31 DOUB occurrence 0",
                kw0 == KEYWORD
                and occ0 == 0
                and entry0.read_length() == N
                and entry0.read_type() == b"DOUB",
                f"kw={kw0!r} occ={occ0} len={entry0.read_length()} type={entry0.read_type()}",
            )
            report.check(
                "later ordinary record shares keyword but occurrence stays 1",
                kw1 == KEYWORD
                and occ1 == 1
                and entry1.read_length() == len(TRAILING_VALUES)
                and entry1.read_type() == b"DOUB"
                and entry1.start != entry0.start,
                f"kw={kw1!r} occ={occ1} start={entry1.start} vs {entry0.start}",
            )

        results = {}
        for label, index in QUERY_INDICES:
            result = inspector.query(KEYWORD, index, occurrence=0)
            results[index] = result
            verify_ok_result(report, fixture, result, f"pristine/file/{label}")

        trailing = inspector.query_many(
            [(KEYWORD, i, 1) for i in range(len(TRAILING_VALUES))]
        )
        for i, (result, expected) in enumerate(
            zip(trailing, TRAILING_VALUES, strict=True)
        ):
            geometry = trailing_cell_geometry(i)[:4]
            verify_ok_result(
                report,
                fixture,
                result,
                f"pristine/file/trailing[{i}]",
                geometry=geometry,
                expected=expected,
            )
            report.expect(f"pristine/file/trailing[{i}] value", result.value, expected)
            report.expect(
                f"pristine/file/trailing[{i}] occurrence", result.occurrence, 1
            )

        # The entry method on a lazy_read-style record is the same entry.
        direct = records[0][2].read_cell(INDEX_LAST)
        report.check(
            "UnformattedResArray.read_cell entry works",
            direct.ok
            and direct.value == index_value(INDEX_LAST)
            and direct.occurrence == 0,
            f"ok={direct.ok} value={direct.value!r}",
        )

    return {
        "big_results": {str(k): v.as_dict() for k, v in results.items()},
        "trailing_results": [r.as_dict() for r in trailing],
    }


def run_lazy_source_round(report: Report) -> dict[str, Any]:
    source = build_extent_source()
    with resfo.CellInspector(source) as inspector:
        results = inspector.query_many(
            [(KEYWORD, index, 0) for _label, index in QUERY_INDICES]
            + [(KEYWORD, i, 1) for i in range(len(TRAILING_VALUES))]
        )
        big = results[: len(QUERY_INDICES)]
        trailing = results[len(QUERY_INDICES) :]
        for (label, _index), result in zip(QUERY_INDICES, big, strict=True):
            verify_ok_result(report, None, result, f"lazy-object/{label}")
        for i, (result, expected) in enumerate(
            zip(trailing, TRAILING_VALUES, strict=True)
        ):
            report.check(
                f"lazy-object/trailing[{i}] ok",
                result.ok and result.value == expected,
                f"value={result.value!r}",
            )
        served_via_inspector = inspector.bytes_served

    report.check(
        "on-demand object served only tiny payload",
        source.bytes_served < 64 * 1024 and source.max_read <= 24,
        f"read_at calls={source.read_count} total={source.bytes_served} "
        f"max_read={source.max_read} inspector_accounted={served_via_inspector}",
    )
    report.check(
        "virtual array is 16 GiB but no whole-array read happened",
        fixture_total_size() > (1 << 34) and source.max_read <= 24,
        f"virtual_size={fixture_total_size()}",
    )
    return {
        "served_bytes": source.bytes_served,
        "max_read": source.max_read,
        "read_calls": source.read_count,
        "results": [r.as_dict() for r in results],
    }


def mutate_last_tail(fixture: Path) -> dict[str, int]:
    _group, _head, _element, tail = cell_offset(INDEX_LAST)
    with open(fixture, "r+b") as handle:
        handle.seek(tail)
        handle.write(marker(FULL_MARKER_BYTES))  # 8000: full-group length
    return {
        "last_tail_offset": tail,
        "new_tail_marker": FULL_MARKER_BYTES,
        "correct_last_marker": LAST_MARKER_BYTES,
    }


def run_corrupted_round(
    report: Report, fixture: Path, mutation: dict[str, int]
) -> dict[str, Any]:
    last_group = LAST_GROUP
    last_tail = mutation["last_tail_offset"]
    raw_tail = int.from_bytes(raw_read(fixture, last_tail, 4), "big", signed=True)
    report.expect(
        "mutation visible in real bytes: last tail = full group length",
        raw_tail,
        FULL_MARKER_BYTES,
    )

    with resfo.CellInspector(fixture) as inspector:
        last_cells = [
            ("last group first cell (2147483000)", INDEX_JUNCTION_LAST_AFTER),
            ("last group final cell", INDEX_LAST),
        ]
        corrupted_results = {}
        for label, index in last_cells:
            result = inspector.query(KEYWORD, index, occurrence=0)
            corrupted_results[str(index)] = result.as_dict()
            report.check(
                f"corrupted/{label} is rejected as group validation failure",
                (not result.ok)
                and result.value is None
                and result.expected_marker == LAST_MARKER_BYTES
                and result.head_marker == LAST_MARKER_BYTES
                and result.tail_marker == FULL_MARKER_BYTES
                and result.group == last_group
                and result.group_tail_offset == last_tail
                and result.error is not None
                and "tail marker" in result.error,
                f"ok={result.ok} head={result.head_marker} tail={result.tail_marker} "
                f"error={result.error}",
            )
            raw_head = int.from_bytes(
                raw_read(fixture, result.group_head_offset, 4), "big", signed=True
            )
            report.expect(
                f"corrupted/{label}: untouched head still correct",
                raw_head,
                LAST_MARKER_BYTES,
            )

        # The cell immediately before the last group belongs to the last
        # COMPLETE group and must still query independently.
        earlier = inspector.query(KEYWORD, INDEX_JUNCTION_LAST_BEFORE, occurrence=0)
        verify_ok_result(
            report, fixture, earlier, "corrupted/earlier-full-group boundary cell"
        )

        for label, index in [
            ("element 0", INDEX_FIRST),
            ("first junction before", INDEX_JUNCTION_A_BEFORE),
            ("first junction after", INDEX_JUNCTION_A_AFTER),
        ]:
            result = inspector.query(KEYWORD, index, occurrence=0)
            verify_ok_result(report, fixture, result, f"corrupted/earlier/{label}")

        trailing = inspector.query_many([(KEYWORD, i, 1) for i in range(4)])
        trailing_ok = all(
            r.ok and r.value == v
            for r, v in zip(trailing, TRAILING_VALUES, strict=True)
        )
        report.check(
            "corrupted/second same-keyword occurrence still independent",
            trailing_ok,
            f"values={[r.value for r in trailing]}",
        )

    return {"corrupted_last_cells": corrupted_results}


def run_boundary_header_checks(report: Report) -> dict[str, Any]:
    def parse_headers(buffer: bytes) -> list[resfo.CellResult]:
        return list(resfo.lazy_read(io.BytesIO(buffer), resfo.Format.UNFORMATTED))

    m16 = marker(16)
    # n = 2**31 - 1: one representable signed header.
    single = (
        m16 + KEY_BYTES + (SCALE - 1).to_bytes(4, "big", signed=True) + b"DOUB" + m16
    )
    entries = parse_headers(single)
    e = entries[0]
    count_field = single[12:16]
    report.check(
        "n=2^31-1 uses a single representable signed header",
        len(entries) == 1
        and e.read_length() == SCALE - 1
        and e.read_type() == b"DOUB"
        and count_field == (SCALE - 1).to_bytes(4, "big", signed=True)
        and b"X231" not in single,
        f"length={e.read_length()} count_field={int.from_bytes(count_field, 'big', signed=True)}",
    )

    # n = 2**31: X231 high -1, same-keyword low count 0.
    x231_exact = big_record_header_blob()
    entries = parse_headers(x231_exact)
    e = entries[0]
    report.check(
        "n=2^31 uses X231 pair with low count 0 and combines to 2**31",
        len(entries) == 1
        and e.read_length() == SCALE
        and e.read_type() == b"DOUB"
        and x231_exact[12:16] == (-1).to_bytes(4, "big", signed=True)
        and x231_exact[36:40] == (0).to_bytes(4, "big", signed=True),
        f"length={e.read_length()}",
    )

    # n = 2**31 + 1: actual two counts combine (-1, 1).
    x231_plus = header_record(KEY_BYTES, -1, b"X231") + header_record(
        KEY_BYTES, 1, b"DOUB"
    )
    entries = parse_headers(x231_plus)
    e = entries[0]
    report.check(
        "n=2^31+1 combines high -1 with low 1 -> 2**31+1",
        len(entries) == 1
        and e.read_length() == SCALE + 1
        and x231_plus[36:40] == (1).to_bytes(4, "big", signed=True),
        f"length={e.read_length()}",
    )

    # Writer boundary behavior mirrors the reader contract.
    buf = io.BytesIO()
    uwrite.write_array_header(buf, KEYWORD, b"DOUB", SCALE)
    written = buf.getvalue()
    report.check(
        "writer emits mandated X231(-1)+low0 pair for exactly 2**31",
        written == x231_exact,
        f"bytes={len(written)}",
    )
    buf = io.BytesIO()
    uwrite.write_array_header(buf, KEYWORD, b"DOUB", SCALE - 1)
    report.check("writer keeps single header for 2**31-1", buf.getvalue() == single)

    return {"2^31-1": SCALE - 1, "2^31": SCALE, "2^31+1": SCALE + 1}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="GSB1109 resfo X231 cell tally checker"
    )
    parser.add_argument(
        "--workdir",
        default=None,
        help="directory for the sparse fixture and JSON report "
        "(default: a fresh temp directory)",
    )
    args = parser.parse_args(argv)

    workdir = (
        Path(args.workdir)
        if args.workdir
        else Path(tempfile.mkdtemp(prefix="gsb1109-cell-"))
    )
    workdir.mkdir(parents=True, exist_ok=True)
    fixture = workdir / "wellsite_x231_n2p31_DOUB.unrst"

    report = Report()
    print(f"workdir: {workdir}")
    print(f"fixture: {fixture}")

    try:
        sparse_info = build_sparse_fixture(fixture)
        report.check(
            "sparse fixture built without expanding 2**31 cells",
            sparse_info["apparent_size"] == fixture_total_size()
            and sparse_info["allocated_bytes"] < 4 * 1024 * 1024,
            f"apparent={sparse_info['apparent_size']} bytes "
            f"({sparse_info['apparent_size'] / (1 << 30):.2f} GiB), "
            f"allocated={sparse_info['allocated_bytes']} bytes "
            f"across {sparse_info['touched_groups']} touched groups",
        )

        pristine = run_pristine_file_round(report, fixture)
        lazy_round = run_lazy_source_round(report)
        mutation = mutate_last_tail(fixture)
        corrupted = run_corrupted_round(report, fixture, mutation)
        boundaries = run_boundary_header_checks(report)
    except Exception as exc:  # noqa: BLE001 - report and exit nonzero
        report.check(
            "runner raised an exception", False, f"{type(exc).__name__}: {exc}"
        )
        traceback.print_exc()

    payload = {
        "workdir": str(workdir),
        "fixture": str(fixture),
        "sparse_info": sparse_info if "sparse_info" in locals() else None,
        "mutation": mutation if "mutation" in locals() else None,
        "boundaries": boundaries if "boundaries" in locals() else None,
        "pristine_file": pristine if "pristine" in locals() else None,
        "lazy_object": lazy_round if "lazy_round" in locals() else None,
        "corrupted": corrupted if "corrupted" in locals() else None,
        "checks": report.checks,
        "failures": report.failures,
    }
    report_path = workdir / "cell_report.json"
    report_path.write_text(json.dumps(payload, indent=2, default=str))
    print(f"\nreport written: {report_path}")
    print(f"total checks: {len(report.checks)}, failures: {report.failures}")
    return 1 if report.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
