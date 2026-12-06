"""Local forensic verification entry for ``.Z`` (Unix ``compress`` LZW) volumes.

A quality ticket records the restored body length and CRC32 of a body interval,
but the keeper only has the original ``.Z`` disk.  This module adds a local
review entry that, for every half-open body interval ``[start, end)`` supplied
by a work order, reports:

* the number of body bytes actually covered and their standard CRC32
  (the same value as ``zlib.crc32(body[start:end])``);
* the earliest and latest compressed code positions whose expansions actually
  contribute bytes to the interval.  An interval may start inside one code's
  expanded string and end inside another's; the cut offsets inside those
  boundary codes are reported as well;
* the unreceived body range when a truncated disk stops before the ticket end;
* the tail state of the compressed volume and the evidence that decides whether
  the disk is known to be truncated or only a readable prefix.

The full decompressed body is never materialised: the LZW dictionary tables are
held and each code's expanded chunk is folded straight into the per-interval
CRC accumulators.  Several, possibly overlapping, intervals on one volume are
served by a single decode pass.

The code parser mirrors the historical :func:`unlzw3.unlzw` reader rules exactly,
including the width-change / clear alignment flush quirk, but it never raises
on a truncated tail: it records the terminal condition and returns the
readable prefix.

The command line entry point is::

    python -m unlzw3.verify workorder.json
    python -m unlzw3.verify --volume disk.Z --interval 100:200 --interval 150:300
    unlzw3-verify workorder.json            # when the package is installed

The work order is JSON with the shape::

    {
      "volume": "disk.Z",
      "original_compressed_length": 12345,
      "tickets": [
        {"id": "T1", "start": 100, "end": 200},
        {"id": "T2", "start": 150, "end": 300,
         "expected_crc32": "0x12345678", "expected_length": 150}
      ]
    }

``original_compressed_length`` is the independent paper-slip evidence of the
published compressed byte length.  It is optional; without it a clean-looking
tail is reported as a readable prefix with insufficient evidence rather than
being certified as complete.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

__all__ = [
    "VerifyError",
    "InvalidZHeader",
    "Interval",
    "CodeCoordinate",
    "BoundaryCode",
    "TicketReport",
    "VolumeReport",
    "crc32_combine",
    "parse_interval",
    "analyze_bytes",
    "verify_intervals",
    "review_workorder",
    "verify_workorder",
    "verify",
    "load_workorder",
    "main",
]

MAGIC = b"\x1f\x9d"
HEADER_BYTES = 3
FIRST_CODE_FILE_BIT = HEADER_BYTES * 8  # bit offset of payload byte 3, LSB-first
CRC_MASK = 0xFFFFFFFF
CRC_POLY_REFLECTED = 0xEDB88320


class VerifyError(ValueError):
    """Base class for work-order or volume verification errors."""


class InvalidZHeader(VerifyError):
    """The supplied bytes do not carry a valid ``.Z`` header."""


@dataclass(frozen=True)
class Interval:
    """A half-open body interval ``[start, end)`` with an optional ticket id."""

    start: int
    end: int
    id: str | None = None
    expected_crc32: int | None = None
    expected_length: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.start, int) or not isinstance(self.end, int):
            raise VerifyError("interval bounds must be integers")
        if self.start < 0 or self.end < self.start:
            raise VerifyError(
                f"invalid half-open interval [{self.start}, {self.end}); "
                "require 0 <= start <= end"
            )


@dataclass
class CodeCoordinate:
    """Precise location of one compressed code symbol in the ``.Z`` volume."""

    code_index: int
    code_value: int
    width_bits: int
    bit_offset: int
    file_bit_offset: int
    byte_offset: int
    bit_in_byte: int
    body_start: int
    body_end: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "code_index": self.code_index,
            "code_value": self.code_value,
            "width_bits": self.width_bits,
            "bit_offset": self.bit_offset,
            "file_bit_offset": self.file_bit_offset,
            "byte_offset": self.byte_offset,
            "bit_in_byte": self.bit_in_byte,
            "body_start": self.body_start,
            "body_end": self.body_end,
        }


@dataclass
class BoundaryCode:
    """A boundary code that actually contributes to a ticket interval."""

    coordinate: CodeCoordinate
    offset_in_code: int
    contributed_bytes: int

    def to_dict(self) -> dict[str, Any]:
        result = self.coordinate.to_dict()
        result["offset_in_code"] = self.offset_in_code
        result["contributed_bytes"] = self.contributed_bytes
        return result


@dataclass
class TicketReport:
    """Verification result for one work-order ticket interval."""

    id: str | None
    start: int
    end: int
    requested_length: int
    length: int
    crc32: int
    crc32_hex: str
    coverage: str
    first_code: BoundaryCode | None
    last_code: BoundaryCode | None
    unreceived: list[dict[str, int]] = field(default_factory=list)
    expected_check: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "start": self.start,
            "end": self.end,
            "requested_length": self.requested_length,
            "length": self.length,
            "crc32": self.crc32,
            "crc32_hex": self.crc32_hex,
            "coverage": self.coverage,
            "first_code": self.first_code.to_dict() if self.first_code else None,
            "last_code": self.last_code.to_dict() if self.last_code else None,
            "unreceived": self.unreceived,
            "expected_check": self.expected_check,
        }


@dataclass
class VolumeReport:
    """Full one-pass verification report for one ``.Z`` volume."""

    source: str | None
    compressed_bytes: int
    sha256: str | None
    header: dict[str, Any]
    declared_compressed_length: int | None
    compressed_bytes_missing: int | None
    evidence_basis: str
    decode_status: str
    verdict: str
    reason: str
    codes_decoded: int
    body_bytes: int
    tail: dict[str, Any] | None
    tickets: list[TicketReport]
    splice_checks: list[dict[str, Any]]
    code_trace: list[CodeCoordinate] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "tool": "unlzw3.verify",
            "volume": {
                "source": self.source,
                "compressed_bytes": self.compressed_bytes,
                "sha256": self.sha256,
                "header": self.header,
                "declared_compressed_length": self.declared_compressed_length,
                "compressed_bytes_missing": self.compressed_bytes_missing,
                "evidence_basis": self.evidence_basis,
                "decode_status": self.decode_status,
                "verdict": self.verdict,
                "reason": self.reason,
                "codes_decoded": self.codes_decoded,
                "body_bytes": self.body_bytes,
                "tail": self.tail,
            },
            "tickets": [ticket.to_dict() for ticket in self.tickets],
            "splice_checks": self.splice_checks,
            "code_trace": (
                [code.to_dict() for code in self.code_trace]
                if self.code_trace is not None
                else None
            ),
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


def crc32_combine(crc_left: int, crc_right: int, length_right: int) -> int:
    """Combine two standard CRC32 values into the CRC of their concatenation.

    ``crc_left`` is ``zlib.crc32(left)``, ``crc_right`` is
    ``zlib.crc32(right)`` and ``length_right`` is ``len(right)``.  The result
    equals ``zlib.crc32(left + right)``.  This is the standard CRC composition
    used to stitch adjacent ticket segments.
    """

    if length_right < 0:
        raise VerifyError("length_right must be non-negative")

    # CRC registers form a linear shift register over GF(2).  In zlib's
    # external convention the contribution of the left CRC is propagated by
    # 8 * length_right reflected shift steps, independent of the right
    # block's bytes; XOR with the right CRC then gives the concatenation CRC.
    one_bit_matrix = [0] * 32
    for bit in range(32):
        register = 1 << bit
        advanced = (register >> 1) ^ (CRC_POLY_REFLECTED if register & 1 else 0)
        one_bit_matrix[bit] = advanced & CRC_MASK

    def matrix_times(matrix: Sequence[int], vector: int) -> int:
        result = 0
        for bit in range(32):
            if vector & (1 << bit):
                result ^= matrix[bit]
        return result & CRC_MASK

    def matrix_square(matrix: Sequence[int]) -> list[int]:
        return [matrix_times(matrix, row) for row in matrix]

    matrix: Sequence[int] = one_bit_matrix
    shifted_left = crc_left & CRC_MASK
    shift_bits = length_right * 8
    while shift_bits:
        if shift_bits & 1:
            shifted_left = matrix_times(matrix, shifted_left)
        matrix = matrix_square(matrix)
        shift_bits >>= 1

    return (shifted_left ^ (crc_right & CRC_MASK)) & CRC_MASK


def parse_interval(text: str) -> tuple[int, int]:
    """Parse ``"100:200"`` / ``"100,200"`` / ``"[100, 200]"`` into a pair."""

    cleaned = text.strip().strip("[]()")
    for separator in (":", ",", "-"):
        if separator in cleaned:
            parts = cleaned.split(separator)
            if len(parts) != 2:
                continue
            try:
                start = int(parts[0].strip(), 0)
                end = int(parts[1].strip(), 0)
            except ValueError as exc:
                raise VerifyError(f"invalid interval {text!r}") from exc
            if start < 0 or end < start:
                raise VerifyError(f"invalid interval {text!r}: need 0 <= start <= end")
            return start, end
    raise VerifyError(f"invalid interval {text!r}; expected 'start:end'")


def _coerce_crc(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value & CRC_MASK
    text = str(value).strip()
    if not text:
        return None
    return int(text, 0) & CRC_MASK


def _optional_int(spec: dict[str, Any], *keys: str) -> int | None:
    for key in keys:
        if key in spec and spec[key] is not None:
            return int(spec[key])
    return None


def _ticket_identity(spec: dict[str, Any], fallback_id: str | None) -> str | None:
    ticket_id = spec.get("id", spec.get("ticket", spec.get("name", spec.get("label"))))
    return str(ticket_id) if ticket_id is not None else fallback_id


def _parse_interval_spec(spec: Any, fallback_id: str | None = None) -> Interval:
    if isinstance(spec, Interval):
        return spec
    if isinstance(spec, (list, tuple)):
        if len(spec) != 2:
            raise VerifyError(f"interval pair must have exactly two bounds: {spec!r}")
        return Interval(int(spec[0]), int(spec[1]), id=fallback_id)
    if isinstance(spec, str):
        start, end = parse_interval(spec)
        return Interval(start, end, id=fallback_id)
    if isinstance(spec, dict):
        bounds = spec.get("range", spec.get("interval", spec.get("span")))
        crc_value = _coerce_crc(
            spec.get("expected_crc32", spec.get("crc32", spec.get("crc")))
        )
        length_value = _optional_int(spec, "expected_length", "length")
        if bounds is not None:
            parsed = _parse_interval_spec(bounds, fallback_id)
            return Interval(
                parsed.start,
                parsed.end,
                id=_ticket_identity(spec, fallback_id),
                expected_crc32=crc_value,
                expected_length=length_value,
            )
        start_value = spec.get(
            "start", spec.get("begin", spec.get("offset", spec.get("start_byte")))
        )
        end_value = spec.get("end", spec.get("stop", spec.get("end_byte")))
        if start_value is None or end_value is None:
            raise VerifyError(f"ticket interval needs start and end: {spec!r}")
        return Interval(
            int(start_value),
            int(end_value),
            id=_ticket_identity(spec, fallback_id),
            expected_crc32=crc_value,
            expected_length=length_value,
        )
    raise VerifyError(f"unsupported interval specification: {spec!r}")


def load_workorder(source: str | Path | dict[str, Any]) -> tuple[dict[str, Any], Path | None]:
    """Load a work-order JSON mapping.

    Returns the mapping and the directory the order was loaded from (used to
    resolve a relative ``volume`` path).  A dict source is used directly.
    """

    if isinstance(source, dict):
        return source, None
    path = Path(source)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise VerifyError(f"cannot read work order {path}: {exc}") from exc
    try:
        order = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VerifyError(f"work order {path} is not valid JSON: {exc}") from exc
    if isinstance(order, list):
        order = {"tickets": order}
    if not isinstance(order, dict):
        raise VerifyError(f"work order {path} must be a JSON object or ticket list")
    return order, path.parent


def load_workorder_text(raw: str) -> tuple[dict[str, Any], Path | None]:
    """Parse a work-order JSON document supplied as text (e.g. stdin)."""

    try:
        order = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VerifyError(f"work order is not valid JSON: {exc}") from exc
    if isinstance(order, list):
        order = {"tickets": order}
    if not isinstance(order, dict):
        raise VerifyError("work order must be a JSON object or ticket list")
    return order, None


def _extract_intervals(order: dict[str, Any]) -> list[Interval]:
    specs: list[Any] = []
    for key in ("tickets", "intervals", "segments", "ranges"):
        value = order.get(key)
        if isinstance(value, list):
            specs.extend(value)
    if not specs and ("start" in order or "end" in order):
        specs.append(order)
    if not specs:
        raise VerifyError(
            "work order contains no tickets/intervals; expected a 'tickets' list "
            "of {id, start, end} objects"
        )
    intervals: list[Interval] = []
    for index, spec in enumerate(specs):
        intervals.append(_parse_interval_spec(spec, fallback_id=f"T{index + 1}"))
    return intervals


@dataclass
class _TicketState:
    interval: Interval
    role: str = "ticket"
    crc: int = 0
    covered: int = 0
    first_coord: CodeCoordinate | None = None
    first_offset: int | None = None
    last_coord: CodeCoordinate | None = None


def _as_bytearray(data: Any) -> bytearray:
    if isinstance(data, Path):
        data = data.read_bytes()
    try:
        return bytearray(data)
    except (TypeError, ValueError) as exc:
        raise TypeError("volume data must be bytes-like or a Path") from exc


def _coordinate(
    code_index: int,
    code_value: int,
    width_bits: int,
    start_file_bit: int,
    body_start: int,
    body_end: int,
) -> CodeCoordinate:
    return CodeCoordinate(
        code_index=code_index,
        code_value=code_value,
        width_bits=width_bits,
        bit_offset=start_file_bit - FIRST_CODE_FILE_BIT,
        file_bit_offset=start_file_bit,
        byte_offset=start_file_bit // 8,
        bit_in_byte=start_file_bit % 8,
        body_start=body_start,
        body_end=body_end,
    )


def analyze_bytes(
    data: bytes | bytearray | Path | Any,
    intervals: Iterable[Interval | tuple[int, int] | dict[str, Any] | str],
    *,
    declared_compressed_length: int | None = None,
    source: str | None = None,
    compute_sha256: bool = True,
    keep_code_trace: bool = False,
) -> VolumeReport:
    """Run the single streaming verification pass over one ``.Z`` volume.

    ``intervals`` is any iterable of :class:`Interval`, ``(start, end)`` pairs,
    interval strings or work-order ticket dicts.  Returns a
    :class:`VolumeReport`.  Multiple overlapping intervals are all served by
    the same decode pass over ``data``.  When ``keep_code_trace`` is true the
    report additionally carries the coordinate of every decoded code.
    """

    ba_in = _as_bytearray(data)
    inlen = len(ba_in)

    if inlen < HEADER_BYTES:
        raise InvalidZHeader("Invalid Input: length of input too short for processing")
    if ba_in[0] != 0x1F or ba_in[1] != 0x9D:
        raise InvalidZHeader("Invalid Header Flags Byte: Incorrect magic bytes")

    flags = ba_in[2]
    if flags & 0x60:
        raise InvalidZHeader("Invalid Header Flags Byte: Flag byte contains invalid data")

    max_bits = flags & 0x1F
    if max_bits < 9 or max_bits > 16:
        raise InvalidZHeader("Invalid Header Flags Byte: Max code size bits out of range")
    if max_bits == 9:
        max_bits = 10  # 9 doesn't really mean 9 in the compress header

    block_mode = bool(flags & 0x80)
    header = {
        "magic": "1f9d",
        "flags": flags,
        "flags_hex": f"0x{flags:02x}",
        "max_code_bits_field": flags & 0x1F,
        "effective_max_code_bits": max_bits,
        "block_compressed": block_mode,
    }

    if declared_compressed_length is not None:
        declared_compressed_length = int(declared_compressed_length)
    digest = hashlib.sha256(bytes(ba_in)).hexdigest() if compute_sha256 else None

    user_intervals = [_parse_interval_spec(item) for item in intervals]
    if not user_intervals:
        raise VerifyError("at least one interval is required")

    states: list[_TicketState] = [_TicketState(interval=item) for item in user_intervals]

    # Derived union probes for adjacent requested segments, folded into the
    # same pass so the CRC-splice property can be checked without a re-read.
    splice_pairs: list[tuple[int, int, _TicketState]] = []
    ticket_count = len(states)
    for left_idx in range(ticket_count):
        left_interval = states[left_idx].interval
        for right_idx in range(ticket_count):
            if left_idx == right_idx:
                continue
            right_interval = states[right_idx].interval
            if (
                left_interval.end != right_interval.start
                or left_interval.start >= left_interval.end
            ):
                continue
            union = Interval(
                left_interval.start, right_interval.end,
                id=f"__union_{left_idx}_{right_idx}",
            )
            probe = _TicketState(interval=union, role="splice_union")
            states.append(probe)
            splice_pairs.append((left_idx, right_idx, probe))

    prefix: list[int] = [0] * 65536
    suffix: list[int] = [0] * 65536

    bits = 9
    mask = 0x1FF
    end = 256 if block_mode else 255

    terminal: dict[str, Any] | None = None
    codes_decoded = 0
    body_pos = 0
    code_trace: list[CodeCoordinate] | None = [] if keep_code_trace else None

    def account_chunk(
        code_index: int,
        code_value: int,
        width: int,
        start_file_bit: int,
        chunk: bytes,
    ) -> CodeCoordinate:
        nonlocal body_pos
        chunk_start = body_pos
        chunk_end = body_pos + len(chunk)
        coord = _coordinate(
            code_index, code_value, width, start_file_bit, chunk_start, chunk_end
        )
        if code_trace is not None:
            code_trace.append(coord)
        for state in states:
            interval = state.interval
            overlap_start = max(chunk_start, interval.start)
            overlap_end = min(chunk_end, interval.end)
            if overlap_end <= overlap_start:
                continue
            part = chunk[overlap_start - chunk_start:overlap_end - chunk_start]
            state.crc = zlib.crc32(part, state.crc) & CRC_MASK
            state.covered += overlap_end - overlap_start
            if state.first_coord is None and chunk_start <= interval.start < chunk_end:
                state.first_coord = coord
                state.first_offset = interval.start - chunk_start
            state.last_coord = coord
        body_pos = chunk_end
        return coord

    # Header-only volumes are legal empty streams in the old reader.
    if inlen == HEADER_BYTES:
        terminal = {"kind": "clean_eof", "detail": "header only; zero-length body permitted"}
    elif inlen == 4:
        terminal = {
            "kind": "mid_code",
            "stage": "first_code",
            "width_bits": 9,
            "available_bits": 8,
            "missing_bits": 1,
            "bytes_available": 1,
            "detail": "Stream ended in the middle of the first 9-bit code",
        }
    else:
        buf = ba_in[3] + (ba_in[4] << 8)
        final = prev = buf & mask
        buf >>= bits
        left = 16 - bits
        mark = 3
        nxt = 5
        code_start_file_bit = FIRST_CODE_FILE_BIT

        if prev > 255:
            terminal = {
                "kind": "invalid_first_code",
                "code_value": prev,
                "detail": "First code must be a literal",
            }
        else:
            codes_decoded = 1
            first_chunk = bytes([final])
            account_chunk(1, prev, bits, code_start_file_bit, first_chunk)
            code_start_file_bit = FIRST_CODE_FILE_BIT + bits

            while nxt < inlen and terminal is None:
                # If the table will be full after this, increment code size,
                # replicating the historical flush to the next 8*bits boundary.
                if (end >= mask) and (bits < max_bits):
                    rem = (nxt - mark) % bits
                    if rem:
                        rem = bits - rem
                        if rem >= inlen - nxt:
                            terminal = {
                                "kind": "width_alignment_stop",
                                "pending_width_from": bits,
                                "pending_width_to": bits + 1,
                                "alignment_skip_bytes": rem,
                                "remaining_bytes": inlen - nxt,
                                "nxt": nxt,
                                "mark": mark,
                                "detail": (
                                    "Reader stopped at a code-width change before the "
                                    "alignment padding for the wider code was available"
                                ),
                            }
                            break
                        nxt += rem
                    buf = 0
                    left = 0
                    mark = nxt
                    code_start_file_bit = nxt * 8
                    bits += 1
                    mask <<= 1
                    mask += 1

                buf += ba_in[nxt] << left
                nxt += 1
                left += 8
                if left < bits:
                    if nxt == inlen:
                        terminal = {
                            "kind": "mid_code",
                            "stage": "next_code",
                            "width_bits": bits,
                            "available_bits": left,
                            "missing_bits": bits - left,
                            "nxt": nxt,
                            "inlen": inlen,
                            "detail": (
                                "Stream ended after reading the residual bytes of the "
                                "next code; not enough bits to form a code under the "
                                "old reader rules"
                            ),
                        }
                        break
                    buf += ba_in[nxt] << left
                    nxt += 1
                    left += 8

                code = buf & mask
                buf >>= bits
                left -= bits
                codes_decoded += 1
                this_code_start_bit = code_start_file_bit
                code_start_file_bit = this_code_start_bit + bits

                # Process clear code (256) first, including its alignment flush.
                if (code == 256) and block_mode:
                    if code_trace is not None:
                        code_trace.append(
                            _coordinate(
                                codes_decoded, code, bits, this_code_start_bit, body_pos, body_pos
                            )
                        )
                    rem = (nxt - mark) % bits
                    if rem:
                        rem = bits - rem
                        if rem > inlen - nxt:
                            terminal = {
                                "kind": "clear_alignment_stop",
                                "width_bits": bits,
                                "alignment_skip_bytes": rem,
                                "remaining_bytes": inlen - nxt,
                                "nxt": nxt,
                                "mark": mark,
                                "detail": (
                                    "Clear code decoded; reader stopped at the clear "
                                    "alignment boundary before the 9-bit restart"
                                ),
                            }
                            break
                        nxt += rem
                    buf = 0
                    left = 0
                    mark = nxt
                    code_start_file_bit = nxt * 8
                    bits = 9
                    mask = 0x1FF
                    end = 255
                    continue

                temp = code
                stack: list[int] = []

                if code > end:
                    if (code != end + 1) or (prev > end):
                        terminal = {
                            "kind": "invalid_code",
                            "code_value": code,
                            "end": end,
                            "prev": prev,
                            "code_index": codes_decoded,
                            "detail": "Invalid code detected",
                        }
                        break
                    stack.append(final)
                    code = prev

                while code >= 256:
                    stack.append(suffix[code])
                    code = prefix[code]

                stack.append(code)
                final = code

                if end < mask:
                    end += 1
                    prefix[end] = prev
                    suffix[end] = final

                prev = temp

                chunk = bytes(stack[::-1])
                account_chunk(
                    codes_decoded, temp, bits, this_code_start_bit, chunk
                )

            if terminal is None:
                terminal = {
                    "kind": "clean_eof",
                    "nxt": nxt,
                    "inlen": inlen,
                    "left_bits": left,
                    "bits": bits,
                    "detail": (
                        "All complete codes were consumed; the bytes allow a normal "
                        "tail stop"
                    ),
                }

    body_bytes = body_pos

    missing_compressed: int | None = None
    if declared_compressed_length is not None:
        missing_compressed = max(0, declared_compressed_length - inlen)

    decode_status = terminal["kind"] if terminal else "clean_eof"

    if declared_compressed_length is not None:
        evidence_basis = "paper_slip_compressed_length"
        if declared_compressed_length > inlen:
            verdict = "truncated_confirmed_by_paper"
            reason = (
                f"Paper slip records {declared_compressed_length} compressed bytes but the "
                f"volume holds {inlen}; {declared_compressed_length - inlen} compressed bytes "
                "are missing after the readable prefix"
            )
        elif declared_compressed_length == inlen and decode_status == "clean_eof":
            verdict = "complete_supported_by_paper"
            reason = (
                "Declared compressed length matches the volume and decoding ends "
                "at a clean tail"
            )
        elif declared_compressed_length == inlen:
            verdict = "evidence_conflict"
            reason = (
                f"Declared compressed length matches the volume ({inlen}) but the decoder "
                f"tail state is {decode_status}; the disk and paper evidence disagree"
            )
        else:
            verdict = "volume_longer_than_paper"
            reason = (
                f"Volume holds {inlen} bytes, more than the paper record "
                f"{declared_compressed_length}; extra trailing bytes or a mismatched slip"
            )
    elif decode_status == "mid_code":
        evidence_basis = "stream_structure"
        verdict = "truncated_mid_code_structural"
        reason = (
            "The bitstream ends while assembling the next code (residual bytes present but "
            "insufficient bits); the format structure itself proves a cut"
        )
    elif decode_status == "invalid_code" or decode_status == "invalid_first_code":
        evidence_basis = "stream_structure"
        verdict = "invalid_stream"
        reason = terminal.get("detail", "Invalid code detected") if terminal else "invalid stream"
    else:
        evidence_basis = "none"
        verdict = "readable_prefix_evidence_insufficient"
        reason = (
            "No independent compressed-length evidence is supplied and the bytes permit a "
            "normal tail stop; only the readable prefix is reported and the tool does not "
            "certify that the original disk was not truncated"
        )

    ticket_reports: list[TicketReport] = []
    report_by_state: dict[int, TicketReport] = {}
    for state_index, state in enumerate(states):
        if state.role != "ticket":
            continue
        report = _build_ticket_report(state, body_bytes)
        ticket_reports.append(report)
        report_by_state[state_index] = report

    splice_checks: list[dict[str, Any]] = []
    for left_idx, right_idx, union_probe in splice_pairs:
        left_report = report_by_state.get(left_idx)
        right_report = report_by_state.get(right_idx)
        if left_report is None or right_report is None:
            continue
        if left_report.coverage != "complete" or right_report.coverage != "complete":
            continue
        combined_crc = crc32_combine(
            left_report.crc32, right_report.crc32, right_report.length
        )
        splice_checks.append(
            {
                "left": left_report.id,
                "right": right_report.id,
                "left_start": left_report.start,
                "left_end": left_report.end,
                "right_start": right_report.start,
                "right_end": right_report.end,
                "combined_length": left_report.length + right_report.length,
                "combined_crc32": combined_crc,
                "combined_crc32_hex": f"{combined_crc:08x}",
                "union_crc32": union_probe.crc,
                "union_crc32_hex": f"{union_probe.crc:08x}",
                "union_length": union_probe.covered,
                "match": combined_crc == union_probe.crc
                and (left_report.length + right_report.length) == union_probe.covered,
            }
        )

    return VolumeReport(
        source=source,
        compressed_bytes=inlen,
        sha256=digest,
        header=header,
        declared_compressed_length=declared_compressed_length,
        compressed_bytes_missing=missing_compressed,
        evidence_basis=evidence_basis,
        decode_status=decode_status,
        verdict=verdict,
        reason=reason,
        codes_decoded=codes_decoded,
        body_bytes=body_bytes,
        tail=terminal,
        tickets=ticket_reports,
        splice_checks=splice_checks,
        code_trace=code_trace,
    )


def _build_ticket_report(state: _TicketState, body_bytes: int) -> TicketReport:
    interval = state.interval
    start = interval.start
    end = interval.end
    requested_length = end - start

    if requested_length == 0:
        coverage = "empty"
        length = 0
        crc = 0
        first = None
        last = None
        unreceived: list[dict[str, int]] = []
        if start > body_bytes:
            unreceived.append({"start": start, "end": end, "length": requested_length})
            coverage = "not_received"
    elif start >= body_bytes:
        coverage = "not_received"
        length = 0
        crc = 0
        first = None
        last = None
        unreceived = [{"start": start, "end": end, "length": requested_length}]
    else:
        covered_end = min(end, body_bytes)
        length = state.covered
        crc = state.crc
        if end <= body_bytes:
            coverage = "complete"
            unreceived = []
        else:
            coverage = "partial_prefix"
            unreceived = [{"start": body_bytes, "end": end, "length": end - body_bytes}]

        first = None
        last = None
        if state.first_coord is not None and state.first_offset is not None:
            first_code_end = state.first_coord.body_end
            contributed = min(first_code_end, covered_end) - max(
                state.first_coord.body_start, start
            )
            first = BoundaryCode(
                coordinate=state.first_coord,
                offset_in_code=state.first_offset,
                contributed_bytes=max(0, contributed),
            )
        if state.last_coord is not None:
            last_coord = state.last_coord
            cut = covered_end - last_coord.body_start
            contributed = covered_end - max(last_coord.body_start, start)
            last = BoundaryCode(
                coordinate=last_coord,
                offset_in_code=max(0, cut),
                contributed_bytes=max(0, contributed),
            )

    expected_check = None
    if interval.expected_crc32 is not None or interval.expected_length is not None:
        expected_check = {
            "expected_length": interval.expected_length,
            "actual_length": length,
            "length_match": interval.expected_length is None
            or interval.expected_length == length,
            "expected_crc32": interval.expected_crc32,
            "actual_crc32": crc,
            "crc32_match": interval.expected_crc32 is None
            or interval.expected_crc32 == crc,
        }

    return TicketReport(
        id=interval.id,
        start=start,
        end=end,
        requested_length=requested_length,
        length=length,
        crc32=crc & CRC_MASK,
        crc32_hex=f"{crc & CRC_MASK:08x}",
        coverage=coverage,
        first_code=first,
        last_code=last,
        unreceived=unreceived,
        expected_check=expected_check,
    )


# Public aliases -----------------------------------------------------------

def verify_intervals(
    data: bytes | bytearray | Path | Any,
    intervals: Iterable[Interval | tuple[int, int] | dict[str, Any] | str],
    *,
    declared_compressed_length: int | None = None,
    source: str | None = None,
    compute_sha256: bool = True,
    keep_code_trace: bool = False,
) -> VolumeReport:
    """Alias for :func:`analyze_bytes`."""

    return analyze_bytes(
        data,
        intervals,
        declared_compressed_length=declared_compressed_length,
        source=source,
        compute_sha256=compute_sha256,
        keep_code_trace=keep_code_trace,
    )


def review_workorder(
    workorder: str | Path | dict[str, Any],
    *,
    volume_override: str | Path | None = None,
    keep_code_trace: bool = False,
) -> VolumeReport:
    """Load a work-order JSON document and run the one-pass review."""

    order, base_dir = load_workorder(workorder)
    volume_ref = (
        volume_override
        or order.get("volume")
        or order.get("path")
        or order.get("disk")
        or order.get("file")
    )
    if volume_ref is None:
        raise VerifyError("work order must name a 'volume' .Z path")

    volume_path = Path(str(volume_ref))
    if not volume_path.is_absolute() and base_dir is not None:
        relative_to_order = base_dir / volume_path
        if relative_to_order.exists():
            volume_path = relative_to_order
        else:
            volume_path = Path.cwd() / volume_path

    declared = order.get(
        "original_compressed_length",
        order.get(
            "published_compressed_length",
            order.get("compressed_length", order.get("compressed_bytes")),
        ),
    )
    if declared is not None:
        declared = int(declared)

    intervals = _extract_intervals(order)
    return analyze_bytes(
        volume_path,
        intervals,
        declared_compressed_length=declared,
        source=str(volume_path),
        keep_code_trace=keep_code_trace or bool(order.get("trace_codes")),
    )


verify_workorder = review_workorder


def verify(
    source: str | Path | dict[str, Any] | bytes | bytearray,
    intervals: Iterable[Interval | tuple[int, int] | dict[str, Any] | str] | None = None,
    *,
    declared_compressed_length: int | None = None,
    source_name: str | None = None,
    keep_code_trace: bool = False,
) -> VolumeReport:
    """Single convenience entry point.

    * When ``source`` is a work-order path (``str``/``Path`` to JSON) or a
      work-order mapping and ``intervals`` is omitted, the order drives the
      review via :func:`review_workorder`.
    * When ``source`` is ``.Z`` bytes (or a path to a ``.Z`` file) and
      ``intervals`` is supplied, run :func:`analyze_bytes` in one pass.
    """

    if intervals is None and isinstance(source, (str, Path, dict)):
        return review_workorder(source, keep_code_trace=keep_code_trace)
    if intervals is None:
        raise VerifyError(
            "verify() needs interval specs for a raw .Z volume; pass a work-order "
            "path/mapping or an iterable of [start, end) intervals"
        )
    volume: bytes | bytearray | Path | Any = Path(source) if isinstance(source, str) else source
    return analyze_bytes(
        volume,
        intervals,
        declared_compressed_length=declared_compressed_length,
        source=source_name or (str(volume) if isinstance(volume, Path) else None),
        keep_code_trace=keep_code_trace,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m unlzw3.verify",
        description="Local forensic review of .Z volumes against body interval tickets.",
    )
    parser.add_argument(
        "workorder",
        nargs="?",
        help="Path to the work-order JSON (contains 'volume' and 'tickets').",
    )
    parser.add_argument(
        "--workorder",
        dest="workorder_option",
        help="Alternative way to pass the work-order JSON path.",
    )
    parser.add_argument("--volume", help="Path to the .Z volume (ad-hoc interval mode).")
    parser.add_argument(
        "--interval",
        action="append",
        default=[],
        metavar="START:END",
        help="Half-open body interval; repeat for multiple (overlapping) tickets.",
    )
    parser.add_argument(
        "--compressed-length",
        type=int,
        default=None,
        help="Independent paper evidence: original published compressed byte length.",
    )
    parser.add_argument("--output", help="Write the JSON report to this file instead of stdout.")
    parser.add_argument(
        "--compact", action="store_true",
        help="Emit compact JSON without indentation.",
    )
    parser.add_argument(
        "--no-sha256", action="store_true",
        help="Skip computing the volume SHA-256.",
    )
    parser.add_argument(
        "--trace-codes",
        action="store_true",
        help="Include coordinates of every decoded compressed code in the JSON report.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; returns a process exit code."""

    arguments = list(sys.argv[1:] if argv is None else argv)

    if arguments and arguments[0] in ("crc-combine", "crc32-combine"):
        if len(arguments) != 4:
            print(
                "usage: unlzw3.verify crc-combine CRC_LEFT CRC_RIGHT LENGTH_RIGHT",
                file=sys.stderr,
            )
            return 2
        try:
            combined = crc32_combine(
                int(arguments[1], 0), int(arguments[2], 0), int(arguments[3], 0)
            )
        except (ValueError, VerifyError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
            return 1
        print(json.dumps({"crc32": combined, "crc32_hex": f"{combined:08x}"}))
        return 0

    parser = _build_parser()
    args = parser.parse_args(arguments)

    workorder_path = args.workorder_option or args.workorder
    try:
        if workorder_path:
            if args.volume or args.interval or args.compressed_length is not None:
                raise VerifyError(
                    "when using a work order, do not also pass "
                    "--volume/--interval/--compressed-length"
                )
            if workorder_path == "-":
                order, _base = load_workorder_text(sys.stdin.read())
                report = review_workorder(order, keep_code_trace=args.trace_codes)
            else:
                report = review_workorder(workorder_path, keep_code_trace=args.trace_codes)
        else:
            if not args.volume:
                parser.error("either a work-order path or --volume is required")
            if not args.interval:
                parser.error("at least one --interval START:END is required in ad-hoc mode")
            intervals = [
                Interval(start, end, id=f"T{index + 1}")
                for index, spec in enumerate(args.interval)
                for start, end in [parse_interval(spec)]
            ]
            report = analyze_bytes(
                Path(args.volume),
                intervals,
                declared_compressed_length=args.compressed_length,
                source=str(Path(args.volume)),
                compute_sha256=not args.no_sha256,
                keep_code_trace=args.trace_codes,
            )
    except (VerifyError, OSError, TypeError) as exc:
        error_payload = json.dumps(
            {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
            ensure_ascii=False,
        )
        print(error_payload)
        return 1

    rendered = report.to_json(indent=None if args.compact else 2)
    if args.output:
        output_path = Path(args.output)
        output_path.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
