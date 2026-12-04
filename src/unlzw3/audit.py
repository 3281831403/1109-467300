"""Pre-shipment header-width audit for Unix compress (.Z) volumes.

The archive workflow this module supports:

* an old ``.Z`` volume carries a max-code-width field in its header (often
* 16) that the receiving decoder does not accept;
* the archive disk allows rewriting only that header field (the block-mode
  flag and every compressed body byte stay unchanged);
* before shipping a re-headed copy, every approved header width is checked
  against the untouched body.

For each approved width the audit classifies the patched volume exactly as
the original :func:`unlzw3.unlzw` entry would:

* ``match``       -- the patched stream decodes to the original body;
* ``diverged``    -- the entry decodes it without error but the bytes differ
                     (including one side ending early);
* ``rejected``    -- the original entry raises while decoding the patched
                     bytes;
* ``invalid_header`` -- the requested width cannot be written into the
                     header field.

The comparison is streaming: the reference body is decoded once and each
candidate is driven through the same code generator without accumulating the
candidate output or writing per-candidate temporary files.  The input file is
never modified; an actual re-headed copy is only written when
``emit_minimal`` is requested, using the smallest matching approved width.
"""

from __future__ import annotations

import argparse
import json
import sys
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Sequence

from .unlzw import (
    DecodeEvent,
    HeaderInfo,
    MAX_CODE_WIDTH,
    MIN_CODE_WIDTH,
    effective_max_width,
    iter_decode,
    patch_header_width,
    read_header,
)

DEFAULT_APPROVED_WIDTHS: tuple[int, ...] = (9, 10, 11, 12)
ALL_HEADER_WIDTHS: tuple[int, ...] = tuple(range(MIN_CODE_WIDTH, MAX_CODE_WIDTH + 1))

STATUS_MATCH = "match"
STATUS_DIVERGED = "diverged"
STATUS_REJECTED = "rejected"
STATUS_INVALID_HEADER = "invalid_header"

DIVERGENCE_BYTE_MISMATCH = "byte_mismatch"
DIVERGENCE_CANDIDATE_ENDED = "candidate_ended"
DIVERGENCE_REFERENCE_ENDED = "reference_ended"


class AuditError(ValueError):
    """The audit cannot be performed or the requested copy cannot be emitted."""


@dataclass(frozen=True)
class Position:
    """Reader state at the code that produced a reported output byte."""

    output_offset: int
    code_index: int
    kind: str
    code: int
    bits: int
    mask: int
    table_end: int
    prev_code: int
    final_byte: int
    byte_cursor: int
    leftover_bits: int
    mark_byte: int
    bit_start: int
    bit_end: int
    declared_width: int
    effective_max_width: int
    block_mode: bool

    @classmethod
    def from_event(
        cls, event: DecodeEvent, header: HeaderInfo, output_offset: int = -1
    ) -> "Position":
        return cls(
            output_offset=output_offset,
            code_index=event.index,
            kind=event.kind,
            code=event.code,
            bits=event.bits,
            mask=event.mask,
            table_end=event.table_end,
            prev_code=event.prev_code,
            final_byte=event.final_byte,
            byte_cursor=event.byte_cursor,
            leftover_bits=event.leftover_bits,
            mark_byte=event.mark_byte,
            bit_start=event.bit_start,
            bit_end=event.bit_end,
            declared_width=header.declared_width,
            effective_max_width=header.effective_max_width,
            block_mode=header.block_mode,
        )

    def with_offset(self, output_offset: int) -> "Position":
        return replace(self, output_offset=output_offset)

    @property
    def file_bit_start(self) -> int:
        """Absolute bit offset from the first byte of the .Z file."""
        return self.bit_start + 3 * 8

    @property
    def file_bit_end(self) -> int:
        return self.bit_end + 3 * 8

    def describe(self) -> str:
        return (
            f"code #{self.code_index} ({self.kind}) value={self.code} at {self.bits} bits; "
            f"payload bit {self.bit_start}..{self.bit_end} "
            f"(file bit {self.file_bit_start}..{self.file_bit_end}); "
            f"byte cursor nxt={self.byte_cursor}, mark={self.mark_byte}, "
            f"leftover={self.leftover_bits}; "
            f"state mask=0x{self.mask:X} end={self.table_end} "
            f"prev={self.prev_code} final={self.final_byte}; "
            f"header declared={self.declared_width} "
            f"cap={self.effective_max_width} "
            f"block={'on' if self.block_mode else 'off'}"
        )


@dataclass(frozen=True)
class Divergence:
    """The first actual difference between the reference and a candidate."""

    kind: str
    output_offset: int
    reference_byte: int | None
    candidate_byte: int | None
    reference: Position | None
    candidate: Position | None

    def describe(self) -> str:
        if self.kind == DIVERGENCE_BYTE_MISMATCH:
            if self.reference_byte is None:
                ref = "None"
            else:
                ref = f"{self.reference_byte} (0x{self.reference_byte:02X})"
            if self.candidate_byte is None:
                cand = "None"
            else:
                cand = f"{self.candidate_byte} (0x{self.candidate_byte:02X})"
            head = (
                f"first divergence at decoded byte offset {self.output_offset} (0-based): "
                f"reference byte={ref}, candidate byte={cand}"
            )
        elif self.kind == DIVERGENCE_CANDIDATE_ENDED:
            head = (
                f"candidate ended early at decoded byte offset {self.output_offset} "
                f"(reference still has byte {self.reference_byte} "
                f"0x{self.reference_byte:02X})"
            )
        else:
            head = (
                f"reference ended early at decoded byte offset {self.output_offset} "
                f"(candidate still has byte {self.candidate_byte} "
                f"0x{self.candidate_byte:02X})"
            )
        lines = [head]
        if self.reference is not None:
            lines.append(f"  reference side: {self.reference.describe()}")
        if self.candidate is not None:
            lines.append(f"  candidate side: {self.candidate.describe()}")
        return "\n".join(lines)


@dataclass(frozen=True)
class Rejection:
    """The original entry raised while decoding a patched candidate."""

    error_type: str
    message: str
    output_offset: int
    candidate: Position | None
    reference: Position | None

    def describe(self) -> str:
        lines = [
            f"original unlzw entry rejected the patched header: {self.error_type}: {self.message}",
            f"decoded output produced before the failure: {self.output_offset} bytes",
        ]
        if self.candidate is not None:
            lines.append(f"  candidate state at last code: {self.candidate.describe()}")
        if self.reference is not None:
            lines.append(f"  reference state at that offset: {self.reference.describe()}")
        return "\n".join(lines)


@dataclass
class CandidateVerdict:
    width: int
    effective_max_width: int
    status: str
    output_length: int | None = None
    divergence: Divergence | None = None
    rejection: Rejection | None = None
    error: str | None = None

    @property
    def is_legal(self) -> bool:
        return self.status == STATUS_MATCH

    def summary_line(self) -> str:
        note = ""
        if self.status == STATUS_MATCH:
            note = "decodes the original body exactly"
        elif self.status == STATUS_INVALID_HEADER:
            note = f"header field invalid: {self.error}"
        elif self.divergence is not None:
            div = self.divergence
            if div.kind == DIVERGENCE_BYTE_MISMATCH:
                note = (
                    f"first diff at byte {div.output_offset}: "
                    f"ref={div.reference_byte} cand={div.candidate_byte}"
                )
            else:
                note = f"{div.kind} at byte {div.output_offset}"
        if self.rejection is not None:
            note = (note + "; " if note else "") + f"entry raises {self.rejection.error_type}"
        return f"  width {self.width:>2} -> {self.status:<15} output={self.output_length}  {note}"


@dataclass
class AuditReport:
    source: str | None
    header: HeaderInfo
    reference_output_length: int
    approved_widths: tuple[int, ...]
    candidates: list[CandidateVerdict] = field(default_factory=list)
    emitted_path: str | None = None
    emitted_width: int | None = None

    @property
    def matching_widths(self) -> list[int]:
        return [c.width for c in self.candidates if c.status == STATUS_MATCH]

    @property
    def minimal_width(self) -> int | None:
        matches = self.matching_widths
        return min(matches) if matches else None

    @property
    def shippable(self) -> bool:
        return bool(self.matching_widths)

    def verdict_for(self, width: int) -> CandidateVerdict | None:
        for candidate in self.candidates:
            if candidate.width == width:
                return candidate
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "header": {
                "flags": f"0x{self.header.flags:02X}",
                "block_mode": self.header.block_mode,
                "declared_width": self.header.declared_width,
                "effective_max_width": self.header.effective_max_width,
            },
            "reference_output_length": self.reference_output_length,
            "approved_widths": list(self.approved_widths),
            "shippable": self.shippable,
            "minimal_width": self.minimal_width,
            "emitted_path": self.emitted_path,
            "emitted_width": self.emitted_width,
            "candidates": [
                {
                    "width": c.width,
                    "effective_max_width": c.effective_max_width,
                    "status": c.status,
                    "output_length": c.output_length,
                    "error": c.error,
                    "divergence": _dataclass_to_dict(c.divergence),
                    "rejection": _dataclass_to_dict(c.rejection),
                }
                for c in self.candidates
            ],
        }

    def format_text(self, detailed: bool = True) -> str:
        lines: list[str] = []
        src = self.source or "<bytes>"
        lines.append(f"unlzw3 header audit: {src}")
        lines.append(
            f"  header flags=0x{self.header.flags:02X} declared_width={self.header.declared_width} "
            f"effective_cap={self.header.effective_max_width} "
            f"block_mode={'on' if self.header.block_mode else 'off'}"
        )
        lines.append(f"  reference body (original header): {self.reference_output_length} bytes")
        lines.append(f"  approved widths: {', '.join(str(w) for w in self.approved_widths)}")
        lines.append("  width   status           output   finding")
        for candidate in self.candidates:
            lines.append(candidate.summary_line())
        if self.shippable:
            lines.append(
                f"  legal candidates: {', '.join(str(w) for w in self.matching_widths)}; "
                f"smallest = {self.minimal_width}"
            )
            if self.emitted_path:
                lines.append(
                    f"  emitted minimal copy: {self.emitted_path} "
                    f"(header width {self.emitted_width})"
                )
        else:
            lines.append(
                "  no approved header decodes the original body exactly; "
                "volume is NOT shippable as-is"
            )
        if detailed:
            for candidate in self.candidates:
                if candidate.divergence is not None:
                    lines.append("")
                    lines.append(f"  [width {candidate.width}] {candidate.divergence.describe()}")
                if candidate.rejection is not None:
                    lines.append("")
                    lines.append(f"  [width {candidate.width}] {candidate.rejection.describe()}")
        return "\n".join(lines)


def _dataclass_to_dict(obj: Any) -> Any:
    if obj is None:
        return None
    if hasattr(obj, "__dataclass_fields__"):
        return {key: _dataclass_to_dict(value) for key, value in obj.__dict__.items()}
    if isinstance(obj, (list, tuple)):
        return [_dataclass_to_dict(item) for item in obj]
    return obj


@dataclass
class _ReferenceIndex:
    output: bytes
    starts: list[int]
    positions: list[Position]

    def position_at(self, offset: int) -> Position:
        if not self.positions:
            raise AuditError("reference stream produced no output")
        index = bisect_right(self.starts, offset) - 1
        if index < 0:
            index = 0
        if index >= len(self.positions):
            index = len(self.positions) - 1
        return self.positions[index]


def _build_reference(data: bytes) -> _ReferenceIndex:
    parts: list[bytes] = []
    starts: list[int] = []
    positions: list[Position] = []
    offset = 0
    header = read_header(data)
    for event in iter_decode(data):
        if not event.output:
            continue
        starts.append(offset)
        positions.append(Position.from_event(event, header, output_offset=offset))
        parts.append(event.output)
        offset += len(event.output)
    return _ReferenceIndex(output=b"".join(parts), starts=starts, positions=positions)


def _audit_candidate(data: bytes, reference: _ReferenceIndex, width: int) -> CandidateVerdict:
    verdict = CandidateVerdict(
        width=width,
        effective_max_width=effective_max_width(width),
        status=STATUS_REJECTED,
    )
    try:
        patched = patch_header_width(data, width)
    except ValueError as exc:
        verdict.status = STATUS_INVALID_HEADER
        verdict.error = str(exc)
        return verdict

    candidate_header = read_header(patched)
    first_divergence: Divergence | None = None
    rejection: Rejection | None = None
    produced = 0
    last_position: Position | None = None

    try:
        for event in iter_decode(patched):
            position = Position.from_event(event, candidate_header)
            last_position = position
            if not event.output:
                continue

            for value in event.output:
                if first_divergence is None:
                    if produced >= len(reference.output):
                        first_divergence = Divergence(
                            kind=DIVERGENCE_REFERENCE_ENDED,
                            output_offset=produced,
                            reference_byte=None,
                            candidate_byte=value,
                            reference=reference.positions[-1].with_offset(len(reference.output) - 1)
                            if reference.positions else None,
                            candidate=position.with_offset(produced),
                        )
                    else:
                        reference_byte = reference.output[produced]
                        if value != reference_byte:
                            first_divergence = Divergence(
                                kind=DIVERGENCE_BYTE_MISMATCH,
                                output_offset=produced,
                                reference_byte=reference_byte,
                                candidate_byte=value,
                                reference=reference.position_at(produced).with_offset(produced),
                                candidate=position.with_offset(produced),
                            )
                produced += 1
    except ValueError as exc:
        reference_position = None
        if reference.positions:
            ref_offset = min(produced, len(reference.output) - 1)
            reference_position = reference.position_at(ref_offset).with_offset(ref_offset)
        rejection = Rejection(
            error_type=type(exc).__name__,
            message=str(exc),
            output_offset=produced,
            candidate=last_position.with_offset(produced) if last_position is not None else None,
            reference=reference_position,
        )

    verdict.output_length = produced
    verdict.divergence = first_divergence

    if rejection is not None:
        verdict.status = STATUS_REJECTED
        verdict.rejection = rejection
        return verdict

    if first_divergence is not None:
        verdict.status = STATUS_DIVERGED
        return verdict

    if produced < len(reference.output):
        reference_byte = reference.output[produced]
        verdict.divergence = Divergence(
            kind=DIVERGENCE_CANDIDATE_ENDED,
            output_offset=produced,
            reference_byte=reference_byte,
            candidate_byte=None,
            reference=reference.position_at(produced).with_offset(produced),
            candidate=last_position.with_offset(produced) if last_position is not None else None,
        )
        verdict.status = STATUS_DIVERGED
        return verdict

    verdict.status = STATUS_MATCH
    return verdict


def audit_bytes(
    data: bytes | bytearray,
    approved_widths: Sequence[int] = DEFAULT_APPROVED_WIDTHS,
    source: str | None = None,
) -> AuditReport:
    """Audit every approved header width against the untouched body.

    ``data`` is the complete original ``.Z`` file bytes.  No candidate output
    is written to disk.
    """
    raw = bytes(data)
    header = read_header(raw)
    reference = _build_reference(raw)

    widths = tuple(approved_widths)
    if not widths:
        raise AuditError("approved_widths must contain at least one header width")

    report = AuditReport(
        source=source,
        header=header,
        reference_output_length=len(reference.output),
        approved_widths=widths,
    )
    for width in widths:
        report.candidates.append(_audit_candidate(raw, reference, int(width)))
    return report


#: Short alias for :func:`audit_bytes` for callers that prefer ``audit(...)``.
audit = audit_bytes


def emit_minimal_copy(data: bytes, width: int, destination: str | Path) -> Path:
    """Write a re-headed copy at ``width`` and verify body/flag preservation."""
    original = bytes(data)
    patched = patch_header_width(original, width)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(patched)

    written = destination.read_bytes()
    if written[3:] != original[3:]:
        raise AuditError(f"body bytes changed while emitting {destination}")
    if (written[2] & 0x80) != (original[2] & 0x80):
        raise AuditError(f"block-mode flag changed while emitting {destination}")
    if written[2] & 0x1F != width:
        raise AuditError(f"header width field was not set to {width}")
    return destination


def audit_file(
    path: str | Path,
    approved_widths: Sequence[int] = DEFAULT_APPROVED_WIDTHS,
    emit_minimal: bool = False,
    emit_path: str | Path | None = None,
) -> AuditReport:
    """Read a ``.Z`` volume, audit it, and optionally emit the smallest legal
    re-headed copy.  The source file is opened read-only and never modified."""
    source = Path(path)
    data = source.read_bytes()
    report = audit_bytes(data, approved_widths=approved_widths, source=str(source))

    if emit_minimal:
        width = report.minimal_width
        if width is None:
            approved = list(report.approved_widths)
            raise AuditError(
                f"{source}: no approved width in {approved} decodes the body exactly"
            )
        if emit_path is None:
            destination = source.with_suffix(f".w{width}.Z")
        else:
            destination = Path(emit_path)
        emitted = emit_minimal_copy(data, width, destination)
        report.emitted_path = str(emitted)
        report.emitted_width = width

    return report


def _parse_widths(text: str) -> tuple[int, ...]:
    widths = tuple(int(part.strip()) for part in text.split(",") if part.strip())
    for width in widths:
        if not (MIN_CODE_WIDTH <= width <= MAX_CODE_WIDTH):
            raise argparse.ArgumentTypeError(
                f"header width must be between {MIN_CODE_WIDTH} and {MAX_CODE_WIDTH}"
            )
    if not widths:
        raise argparse.ArgumentTypeError("at least one approved width is required")
    return widths


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unlzw3.audit",
        description=(
            "Audit approved .Z header max-code-width candidates "
            "against the compressed body."
        ),
    )
    parser.add_argument("file", help="path to the original .Z volume")
    parser.add_argument(
        "--approved",
        type=_parse_widths,
        default=DEFAULT_APPROVED_WIDTHS,
        help=(
            "comma-separated approved header widths (default: "
            f"{','.join(map(str, DEFAULT_APPROVED_WIDTHS))})"
        ),
    )
    parser.add_argument(
        "--all-widths",
        action="store_true",
        help=f"audit every valid header width {MIN_CODE_WIDTH}..{MAX_CODE_WIDTH}",
    )
    parser.add_argument(
        "--emit-minimal",
        action="store_true",
        help="write an actual re-headed copy using the smallest matching approved width",
    )
    parser.add_argument("--emit-path", help="destination path for the emitted minimal copy")
    parser.add_argument("--json", action="store_true", help="emit the full report as JSON")
    parser.add_argument("--no-details", action="store_true", help="only print the verdict table")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    widths = ALL_HEADER_WIDTHS if args.all_widths else args.approved

    try:
        report = audit_file(
            args.file,
            approved_widths=widths,
            emit_minimal=args.emit_minimal,
            emit_path=args.emit_path,
        )
    except (AuditError, ValueError, OSError) as exc:
        print(f"unlzw3 audit: error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(report.format_text(detailed=not args.no_details))

    return 0 if report.shippable else 1


if __name__ == "__main__":
    raise SystemExit(main())
