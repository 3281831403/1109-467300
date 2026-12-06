import json
import random
import subprocess
import sys
import zlib
from pathlib import Path

import importlib.resources as pkgr
import pytest

from unlzw3 import unlzw
from unlzw3.verify import (
    Interval,
    InvalidZHeader,
    VerifyError,
    analyze_bytes,
    crc32_combine,
    main as verify_main,
    parse_interval,
    review_workorder,
)


@pytest.fixture(scope="module")
def hello_z() -> bytes:
    with pkgr.as_file(pkgr.files(__package__).joinpath("hello.Z")) as path:
        return path.read_bytes()


@pytest.fixture(scope="module")
def lipsum_z() -> bytes:
    with pkgr.as_file(pkgr.files(__package__).joinpath("lipsum.com.Z")) as path:
        return path.read_bytes()


@pytest.fixture(scope="module")
def clear10_z() -> bytes:
    with pkgr.as_file(pkgr.files(__package__).joinpath("fixtures", "clear10.Z")) as path:
        return path.read_bytes()


@pytest.fixture(scope="module")
def clear10_body() -> bytes:
    with pkgr.as_file(pkgr.files(__package__).joinpath("fixtures", "clear10.body.txt")) as path:
        return path.read_bytes()


def _physical_code_value(data: bytes, coordinate) -> int:
    value = 0
    for bit in range(coordinate.width_bits):
        position = coordinate.file_bit_offset + bit
        value |= ((data[position // 8] >> (position % 8)) & 1) << bit
    return value


def _lzw_encode(text: bytes, max_bits: int = 16) -> bytes:
    out = bytearray([0x1F, 0x9D, 0x80 | max_bits])
    accumulator = 0
    buffered_bits = 0

    def write_code(code: int, width: int) -> None:
        nonlocal accumulator, buffered_bits
        accumulator |= code << buffered_bits
        buffered_bits += width
        while buffered_bits >= 8:
            out.append(accumulator & 0xFF)
            accumulator >>= 8
            buffered_bits -= 8

    if not text:
        return bytes(out)

    bits = 9
    mask = 0x1FF
    end = 256

    def grow_if_due() -> None:
        nonlocal bits, mask
        if (end >= mask) and (bits < max_bits):
            bits += 1
            mask = (mask << 1) | 1

    table = {bytes([index]): index for index in range(256)}
    next_code = 257
    emitted = 0

    def emit(code: int) -> None:
        nonlocal end, emitted
        emitted += 1
        if emitted == 1:
            write_code(code, 9)
            return
        grow_if_due()
        write_code(code, bits)
        if end < mask:
            end += 1

    phrase = text[0:1]
    for char in text[1:]:
        candidate = phrase + bytes([char])
        if candidate in table:
            phrase = candidate
            continue
        emit(table[phrase])
        if next_code <= (1 << max_bits) - 1:
            table[candidate] = next_code
            next_code += 1
        phrase = bytes([char])
    emit(table[phrase])
    if buffered_bits:
        out.append(accumulator & 0xFF)
    return bytes(out)


def test_crc32_combine_matches_concatenation():
    random.seed(62803)
    assert crc32_combine(0, zlib.crc32(b"") & 0xFFFFFFFF, 0) == 0
    for right_length in (0, 1, 9, 100, 4096, 50000):
        left = bytes(random.randrange(256) for _ in range(random.randrange(0, 4000)))
        right = bytes(random.randrange(256) for _ in range(right_length))
        combined = crc32_combine(
            zlib.crc32(left) & 0xFFFFFFFF,
            zlib.crc32(right) & 0xFFFFFFFF,
            len(right),
        )
        assert combined == (zlib.crc32(left + right) & 0xFFFFFFFF)


def test_parse_interval_forms():
    assert parse_interval("100:200") == (100, 200)
    assert parse_interval("100, 200") == (100, 200)
    assert parse_interval("[0x10, 0x20]") == (16, 32)
    with pytest.raises(ValueError):
        parse_interval("nope")
    with pytest.raises(ValueError):
        Interval(10, 2)


def test_hello_interval_checksums_and_boundary_codes(hello_z):
    body = unlzw(hello_z)
    assert body == b"He110\n"
    intervals = [(0, 1), (1, 3), (2, 5), (5, 6), (0, 6)]
    report = analyze_bytes(hello_z, intervals, source="hello.Z", compute_sha256=False)
    assert report.body_bytes == len(body) == 6
    assert report.decode_status == "clean_eof"
    for ticket, (start, end) in zip(report.tickets, intervals):
        assert ticket.coverage == "complete"
        assert ticket.length == end - start
        assert ticket.crc32 == zlib.crc32(body[start:end]) & 0xFFFFFFFF
        assert ticket.crc32_hex == f"{ticket.crc32:08x}"
        first = ticket.first_code
        last = ticket.last_code
        assert first.coordinate.body_start <= start < first.coordinate.body_end
        assert first.offset_in_code == start - first.coordinate.body_start
        assert last.coordinate.body_start <= end - 1 < last.coordinate.body_end
        assert last.offset_in_code == end - last.coordinate.body_start
        assert _physical_code_value(hello_z, first.coordinate) == first.coordinate.code_value
        assert _physical_code_value(hello_z, last.coordinate) == last.coordinate.code_value


def test_lipsum_intervals_and_full_code_trace(lipsum_z):
    body = unlzw(lipsum_z)
    assert len(body) == 100172
    splits = [0, 1, 7, 20, 100, 50086, 50123, 100122, 100171, 100172]
    intervals = [(left, right) for left, right in zip(splits, splits[1:])]
    report = analyze_bytes(
        lipsum_z, intervals, compute_sha256=False, keep_code_trace=True
    )
    for ticket, (start, end) in zip(report.tickets, intervals):
        assert ticket.coverage == "complete"
        assert ticket.length == end - start
        assert ticket.crc32 == zlib.crc32(body[start:end]) & 0xFFFFFFFF
    trace = report.code_trace
    assert trace is not None
    assert [code.code_index for code in trace] == list(range(1, len(trace) + 1))
    widths_seen = {code.width_bits for code in trace}
    assert widths_seen >= {9, 10, 11, 12, 13, 14, 15}
    for code in trace:
        assert _physical_code_value(lipsum_z, code) == code.code_value
    position = 0
    for code in trace:
        assert code.body_start == position
        position = code.body_end
    assert position == len(body)
    mid = next(
        ticket
        for ticket in report.tickets
        if ticket.start == 100 and ticket.end == 50086
    )
    neighbor = next(
        ticket
        for ticket in report.tickets
        if ticket.start == 50086 and ticket.end == 50123
    )
    assert mid.last_code.coordinate.code_index == neighbor.first_code.coordinate.code_index
    assert mid.last_code.offset_in_code == neighbor.first_code.offset_in_code == 2


def test_clear_fixture_crosses_width_reset_and_dictionary_clear(clear10_z, clear10_body):
    body = unlzw(clear10_z)
    assert body == clear10_body
    report = analyze_bytes(
        clear10_z, [(0, len(body))], compute_sha256=False, keep_code_trace=True
    )
    trace = report.code_trace
    assert trace is not None
    clear_indices = [code.code_index for code in trace if code.code_value == 256]
    assert len(clear_indices) >= 2
    widths_after_clear = [
        code.width_bits
        for code in trace
        if code.code_index > clear_indices[0]
    ]
    assert 9 in widths_after_clear and 10 in widths_after_clear
    for code in trace:
        assert _physical_code_value(clear10_z, code) == code.code_value
    clear_body_positions = [
        code.body_start for code in trace if code.code_value == 256
    ]
    first_clear_at = clear_body_positions[0]
    intervals = [
        (0, 1000),
        (first_clear_at - 100, first_clear_at + 100),
        (first_clear_at + 1, first_clear_at + 5000),
        (len(body) - 2000, len(body)),
    ]
    report = analyze_bytes(clear10_z, intervals, compute_sha256=False)
    for ticket, (start, end) in zip(report.tickets, intervals):
        assert ticket.coverage == "complete"
        assert ticket.crc32 == zlib.crc32(body[start:end]) & 0xFFFFFFFF


def test_midcode_split_overlapping_tickets_and_splice(clear10_z):
    text = (b"ABCDEFGH" * 60 + b"0123456789" * 30 + b"the quick brown fox " * 40)
    encoded = _lzw_encode(text)
    assert unlzw(encoded) == text
    trace_report = analyze_bytes(
        encoded, [(0, len(text))], compute_sha256=False, keep_code_trace=True
    )
    trace = trace_report.code_trace
    assert any(code.width_bits == 10 for code in trace)
    boundary = next(
        code
        for code in trace
        if code.code_index > 10 and code.body_end - code.body_start >= 4
    )
    cut = boundary.body_start + 2
    left_interval = (0, cut)
    right_interval = (cut, len(text))
    overlap_interval = (cut - 3, cut + 3)
    parent_interval = (0, len(text))
    report = analyze_bytes(
        encoded,
        [
            Interval(*left_interval, id="left"),
            Interval(*right_interval, id="right"),
            Interval(*overlap_interval, id="overlap"),
            Interval(*parent_interval, id="parent"),
        ],
        compute_sha256=False,
    )
    by_id = {ticket.id: ticket for ticket in report.tickets}
    left = by_id["left"]
    right = by_id["right"]
    overlap = by_id["overlap"]
    parent = by_id["parent"]

    assert left.last_code.coordinate.code_index == boundary.code_index
    assert right.first_code.coordinate.code_index == boundary.code_index
    assert left.last_code.coordinate.file_bit_offset == boundary.file_bit_offset
    assert right.first_code.coordinate.file_bit_offset == boundary.file_bit_offset
    assert left.last_code.offset_in_code == 2
    assert right.first_code.offset_in_code == 2
    assert overlap.first_code.coordinate.code_index <= boundary.code_index
    assert overlap.last_code.coordinate.code_index >= boundary.code_index

    combined = crc32_combine(left.crc32, right.crc32, right.length)
    assert combined == parent.crc32
    assert combined == zlib.crc32(text) & 0xFFFFFFFF
    splice = next(
        check
        for check in report.splice_checks
        if check["left"] == "left" and check["right"] == "right"
    )
    assert splice["match"] is True
    assert splice["combined_crc32"] == parent.crc32


def test_overlapping_intervals_share_one_pass_and_workorder(tmp_path, clear10_z, monkeypatch):
    volume = tmp_path / "disk.Z"
    volume.write_bytes(clear10_z)
    work_order = {
        "volume": "disk.Z",
        "original_compressed_length": len(clear10_z),
        "tickets": [
            {"id": "a", "start": 1000, "end": 9000},
            {"id": "b", "start": 8000, "end": 12000},
            {"id": "c", "start": 8500, "end": 8600},
        ],
    }
    order_path = tmp_path / "workorder.json"
    order_path.write_text(json.dumps(work_order))

    original_read_bytes = Path.read_bytes
    reads = {"count": 0}

    def counting_read_bytes(self):
        if self.name == "disk.Z":
            reads["count"] += 1
        return original_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    report = review_workorder(order_path)

    assert reads["count"] == 1
    body = unlzw(clear10_z)
    for ticket in report.tickets:
        start, end = ticket.start, ticket.end
        assert ticket.crc32 == zlib.crc32(body[start:end]) & 0xFFFFFFFF
    a = next(t for t in report.tickets if t.id == "a")
    b = next(t for t in report.tickets if t.id == "b")
    c = next(t for t in report.tickets if t.id == "c")
    assert a.first_code.coordinate.code_index <= c.first_code.coordinate.code_index
    assert c.last_code.coordinate.code_index <= b.last_code.coordinate.code_index
    assert report.verdict == "complete_supported_by_paper"


def test_clean_stop_with_paper_length_proves_truncation(hello_z, tmp_path):
    truncated = hello_z[:5]
    assert unlzw(truncated) == b"H"
    work_order = {
        "volume": str(tmp_path / "cut.Z"),
        "original_compressed_length": len(hello_z),
        "tickets": [{"id": "ticket", "start": 0, "end": 6}],
    }
    (tmp_path / "cut.Z").write_bytes(truncated)
    order_path = tmp_path / "wo.json"
    order_path.write_text(json.dumps(work_order))

    report = review_workorder(order_path)
    volume = report.to_dict()["volume"]
    assert volume["decode_status"] == "clean_eof"
    assert volume["verdict"] == "truncated_confirmed_by_paper"
    assert volume["compressed_bytes_missing"] == len(hello_z) - 5
    ticket = report.tickets[0]
    assert ticket.coverage == "partial_prefix"
    assert ticket.length == 1
    assert ticket.crc32 == zlib.crc32(b"H") & 0xFFFFFFFF
    assert ticket.unreceived == [{"start": 1, "end": 6, "length": 5}]
    assert ticket.first_code.coordinate.code_index == 1
    assert ticket.last_code.coordinate.code_index == 1


def test_clean_stop_without_evidence_is_insufficient(hello_z):
    cut = hello_z[:5]
    report = analyze_bytes(cut, [Interval(0, 6, id="t")], compute_sha256=False)
    assert report.verdict == "readable_prefix_evidence_insufficient"
    assert report.evidence_basis == "none"
    ticket = report.tickets[0]
    assert ticket.coverage == "partial_prefix"
    assert ticket.unreceived == [{"start": 1, "end": 6, "length": 5}]

    full_report = analyze_bytes(hello_z, [Interval(0, 6, id="t")], compute_sha256=False)
    assert full_report.verdict == "readable_prefix_evidence_insufficient"
    assert full_report.tickets[0].coverage == "complete"


def test_header_only_and_one_payload_byte(hello_z):
    header_only = hello_z[:3]
    report = analyze_bytes(header_only, [Interval(0, 3)], compute_sha256=False)
    assert report.body_bytes == 0
    assert report.decode_status == "clean_eof"
    assert report.tickets[0].coverage == "not_received"
    assert report.tickets[0].unreceived == [{"start": 0, "end": 3, "length": 3}]

    one_byte = hello_z[:4]
    report = analyze_bytes(one_byte, [Interval(0, 1)], compute_sha256=False)
    assert report.decode_status == "mid_code"
    assert report.verdict == "truncated_mid_code_structural"
    assert report.tail["stage"] == "first_code"
    assert report.tail["missing_bits"] == 1


def test_mid_code_cut_reports_readable_prefix(lipsum_z):
    full_body = unlzw(lipsum_z)
    cut_length = None
    for length in range(5, 2000):
        cut = lipsum_z[:length]
        try:
            unlzw(cut)
        except ValueError as exc:
            if "middle of a code" in str(exc) and length >= 20:
                cut_length = length
                break
    assert cut_length is not None

    cut = lipsum_z[:cut_length]
    report = analyze_bytes(
        cut, [Interval(0, len(full_body), id="big")], compute_sha256=False
    )
    assert report.decode_status == "mid_code"
    assert report.verdict == "truncated_mid_code_structural"
    tail = report.tail
    assert tail["available_bits"] < tail["width_bits"]
    assert report.body_bytes > 0
    ticket = report.tickets[0]
    assert ticket.coverage == "partial_prefix"
    assert ticket.length == report.body_bytes
    assert ticket.crc32 == zlib.crc32(full_body[: report.body_bytes]) & 0xFFFFFFFF
    assert ticket.unreceived == [
        {
            "start": report.body_bytes,
            "end": len(full_body),
            "length": len(full_body) - report.body_bytes,
        }
    ]


def test_clear_alignment_stop_cut_is_classified(clear10_z):
    found = None
    for length in range(53440, 53456):
        report = analyze_bytes(
            clear10_z[:length], [Interval(0, 1)], compute_sha256=False
        )
        if report.decode_status == "clear_alignment_stop":
            found = (length, report)
            break
    assert found is not None
    length, report = found
    assert report.tail["alignment_skip_bytes"] > 0
    full_body = unlzw(clear10_z)
    assert report.body_bytes <= len(full_body)
    prefix_ticket = analyze_bytes(
        clear10_z[:length], [Interval(0, report.body_bytes)], compute_sha256=False
    ).tickets[0]
    assert prefix_ticket.crc32 == zlib.crc32(full_body[: report.body_bytes]) & 0xFFFFFFFF


def test_invalid_headers_raise():
    with pytest.raises(InvalidZHeader):
        analyze_bytes(b"not a z file", [(0, 1)])
    with pytest.raises(InvalidZHeader):
        analyze_bytes(b"\x1f\x9d\x00", [(0, 1)])
    with pytest.raises(InvalidZHeader):
        analyze_bytes(b"\x1f\x9d\x40", [(0, 1)])


def test_expected_ticket_values_are_checked(tmp_path, hello_z):
    body = unlzw(hello_z)
    order = {
        "volume": str(tmp_path / "hello.Z"),
        "tickets": [
            {"id": "match", "start": 0, "end": 6, "expected_length": 6,
             "expected_crc32": f"0x{zlib.crc32(body) & 0xFFFFFFFF:08x}"},
            {"id": "mismatch", "start": 0, "end": 6, "expected_length": 5,
             "expected_crc32": 0},
        ],
    }
    (tmp_path / "hello.Z").write_bytes(hello_z)
    path = tmp_path / "wo.json"
    path.write_text(json.dumps(order))
    report = review_workorder(path)
    checks = {ticket.id: ticket.expected_check for ticket in report.tickets}
    assert checks["match"]["length_match"] is True
    assert checks["match"]["crc32_match"] is True
    assert checks["mismatch"]["length_match"] is False
    assert checks["mismatch"]["crc32_match"] is False


def test_cli_workorder_json_and_adhoc(tmp_path, hello_z, capsys):
    work_order = {
        "volume": str(tmp_path / "hello.Z"),
        "original_compressed_length": len(hello_z),
        "tickets": [
            {"id": "first", "start": 0, "end": 3},
            {"id": "second", "start": 3, "end": 6},
        ],
    }
    (tmp_path / "hello.Z").write_bytes(hello_z)
    order_path = tmp_path / "wo.json"
    order_path.write_text(json.dumps(work_order))

    exit_code = verify_main([str(order_path)])
    assert exit_code == 0
    rendered = json.loads(capsys.readouterr().out)
    assert rendered["ok"] is True
    assert [ticket["id"] for ticket in rendered["tickets"]] == ["first", "second"]
    assert rendered["splice_checks"][0]["match"] is True

    exit_code = verify_main(
        ["--volume", str(tmp_path / "hello.Z"), "--interval", "0:6", "--compact"]
    )
    assert exit_code == 0
    rendered = json.loads(capsys.readouterr().out)
    assert rendered["tickets"][0]["crc32_hex"] == f"{zlib.crc32(unlzw(hello_z)):08x}"

    exit_code = verify_main(["crc-combine", "0", "0", "0"])
    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["crc32"] == 0


def test_public_dispatch_and_package_exports(hello_z, tmp_path):
    import unlzw3
    from unlzw3 import verify as verify_module
    from unlzw3.verify import verify as verify_dispatch

    assert unlzw3.verify is verify_module
    assert callable(unlzw3.verify_intervals)
    assert callable(unlzw3.review_workorder)
    assert callable(unlzw3.crc32_combine)

    direct = verify_dispatch(hello_z, [(0, 6)])
    assert direct.tickets[0].crc32 == (zlib.crc32(unlzw(hello_z)) & 0xFFFFFFFF)

    volume_path = tmp_path / "hello.Z"
    volume_path.write_bytes(hello_z)
    via_path = verify_dispatch(str(volume_path), [Interval(0, 6, id="p")])
    assert via_path.tickets[0].crc32 == direct.tickets[0].crc32

    order = {"volume": str(volume_path), "tickets": [{"id": "w", "start": 0, "end": 6}]}
    order_path = tmp_path / "wo.json"
    order_path.write_text(json.dumps(order))
    via_order = verify_dispatch(str(order_path))
    assert via_order.tickets[0].id == "w"
    assert via_order.tickets[0].crc32 == direct.tickets[0].crc32

    with pytest.raises(VerifyError):
        verify_dispatch(hello_z)


def test_cli_stdin_workorder(hello_z, tmp_path, monkeypatch, capsys):
    import io

    volume = tmp_path / "hello.Z"
    volume.write_bytes(hello_z)
    order_text = json.dumps(
        {
            "volume": str(volume),
            "tickets": [[0, 3], [3, 6]],
        }
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(order_text))
    assert verify_main(["-"]) == 0
    rendered = json.loads(capsys.readouterr().out)
    body = unlzw(hello_z)
    assert [ticket["crc32_hex"] for ticket in rendered["tickets"]] == [
        f"{zlib.crc32(body[:3]) & 0xFFFFFFFF:08x}",
        f"{zlib.crc32(body[3:]) & 0xFFFFFFFF:08x}",
    ]
    assert rendered["splice_checks"][0]["match"] is True


def test_cli_module_entry_subprocess(tmp_path, hello_z):
    work_order = {
        "volume": str(tmp_path / "hello.Z"),
        "tickets": [{"id": "t", "start": 0, "end": 6}],
    }
    (tmp_path / "hello.Z").write_bytes(hello_z)
    order_path = tmp_path / "wo.json"
    order_path.write_text(json.dumps(work_order))
    completed = subprocess.run(
        [sys.executable, "-m", "unlzw3.verify", str(order_path)],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(Path(__file__).resolve().parents[3]),
    )
    assert completed.returncode == 0, completed.stderr
    rendered = json.loads(completed.stdout)
    assert rendered["tickets"][0]["crc32"] == (zlib.crc32(unlzw(hello_z)) & 0xFFFFFFFF)
