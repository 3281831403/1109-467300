"""
Audit saved send/receive logs from a print control box.

The box speaks a line-numbered, checksummed protocol:

* each received packet is ``N<n> <body>*<checksum>`` where ``checksum`` is the
  bytewise XOR of the ASCII bytes before ``*``;
* the box answers ``ok N<n>`` with the number of the packet it accepted, and a
  receipt may optionally point at the actual received raw line with
  ``ok N<n> -> <raw line>``;
* within one segment each number is accepted at most once, so retransmissions
  of an already accepted number do not deliver anything new;
* after an accepted packet containing ``M110 Nn`` a new segment opens and the
  next packet of that segment must start at ``n + 1``;
* contiguous stretches of the log are closed by a ``record: complete`` or
  ``record: incomplete`` marker stating whether anything is missing.

:func:`audit_log` replays such a log and reports only the commands that are
certain to have been accepted, the acceptances whose original packet is still
ambiguous, and the packets that were rejected. Parsing of the packet bodies
reuses :func:`parse_gcode_lines`, so a packet that splits into several
commands delivers all of them, each pointing back to the same received packet.
Programs that only parse commands are unaffected; this module only reads
saved logs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Union

from . import GcodeLine, parse_gcode_lines

__all__ = [
    "audit_log",
    "AuditReport",
    "DeliveredCommand",
    "AmbiguousAcceptance",
    "ReceivedPacket",
    "Receipt",
]

RECEIPT_PATTERN = re.compile(r"^ok\s+N(\d+)(?:\s*->\s*(.*?))?\s*$", re.IGNORECASE)
RECORD_PATTERN = re.compile(r"^record:\s*(complete|incomplete)\s*$", re.IGNORECASE)
NUMBER_PATTERN = re.compile(r"^[Nn](\d+)\s*(.*)$")


def checksum(text: str) -> int:
    """Bytewise XOR of the ASCII bytes of ``text`` (the part before ``*``)."""
    value = 0
    for char in text:
        value ^= ord(char)
    return value


@dataclass(eq=False)
class ReceivedPacket:
    """A raw packet line received by the box, exactly as logged."""

    raw: str
    number: int
    body: str
    checksum: int
    checksum_ok: bool
    log_index: int
    commands: list[GcodeLine] = field(init=False)

    def __post_init__(self) -> None:
        self.commands = list(parse_gcode_lines(self.body)) if self.checksum_ok else []


@dataclass
class Receipt:
    """An ``ok N<n>`` receipt, optionally pointing at the received raw line."""

    number: int
    raw_ref: str | None
    log_index: int


@dataclass
class DeliveredCommand:
    """A command that is certain to have been accepted by the box."""

    line: GcodeLine
    packet: ReceivedPacket
    segment: int


@dataclass
class AmbiguousAcceptance:
    """An accepted packet number whose original packet is not pinned down."""

    number: int
    segment: int
    candidates: list[ReceivedPacket]
    receipts: list[Receipt]


@dataclass
class AuditReport:
    """Result of auditing a saved send/receive log."""

    delivered: list[DeliveredCommand]
    ambiguous: list[AmbiguousAcceptance]
    rejected: list[ReceivedPacket]


@dataclass
class _Record:
    acceptances: list["_Acceptance"] = field(default_factory=list)
    complete: bool = False


@dataclass(eq=False)
class _Acceptance:
    number: int
    segment: int
    candidates: list[ReceivedPacket]
    receipts: list[Receipt]
    record: _Record


def _parse_packet(line: str, log_index: int) -> ReceivedPacket | None:
    star = line.find("*")
    if star == -1:
        return None
    head, tail = line[:star], line[star + 1 :].strip()
    number_match = NUMBER_PATTERN.match(head)
    if number_match is None or not tail.isdigit():
        return None
    declared = int(tail)
    return ReceivedPacket(
        raw=line,
        number=int(number_match.group(1)),
        body=head,
        checksum=declared,
        checksum_ok=checksum(head) == declared,
        log_index=log_index,
    )


def _parse_events(log: Union[str, Iterable[str]]) -> Iterator[ReceivedPacket | Receipt | bool]:
    if isinstance(log, str):
        lines: Iterable[str] = log.splitlines()
    else:
        lines = log
    for log_index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line or line.startswith((";", "#")):
            continue
        receipt_match = RECEIPT_PATTERN.match(line)
        if receipt_match:
            yield Receipt(
                number=int(receipt_match.group(1)),
                raw_ref=receipt_match.group(2),
                log_index=log_index,
            )
            continue
        record_match = RECORD_PATTERN.match(line)
        if record_match:
            yield record_match.group(1).lower() == "complete"
            continue
        packet = _parse_packet(line, log_index)
        if packet is not None:
            yield packet
            continue
        raise ValueError(f"Unrecognized log line {log_index}: {raw_line!r}")


def _m110_target(packet: ReceivedPacket) -> int | None:
    """Reset target ``n`` if the packet contains ``M110 Nn``, else ``None``."""
    for command in packet.commands:
        if command.command == ("M", 110):
            target = command.get_param("N")
            if target is not None:
                return int(target)
    return None


def _dedupe(packets: Iterable[ReceivedPacket]) -> list[ReceivedPacket]:
    """Collapse retransmitted copies of the same raw line."""
    seen: set[str] = set()
    result = []
    for packet in packets:
        if packet.raw not in seen:
            seen.add(packet.raw)
            result.append(packet)
    return result


def _resolve(
    acceptances: list[_Acceptance],
    segment_opened_by: dict[int, _Acceptance],
    first_of_segment: dict[int, _Acceptance],
) -> None:
    changed = True
    while changed:
        changed = False
        # A packet confirmed for one acceptance cannot belong to another.
        confirmed = {id(a.candidates[0]) for a in acceptances if len(a.candidates) == 1}
        for acceptance in acceptances:
            if len(acceptance.candidates) > 1:
                kept = [p for p in acceptance.candidates if id(p) not in confirmed]
                if len(kept) != len(acceptance.candidates):
                    acceptance.candidates = kept
                    changed = True
        # A segment whose first acceptance opens a complete record starts at
        # that acceptance's number, which pins down the reset that opened it.
        for segment, opener in segment_opened_by.items():
            first = first_of_segment.get(segment)
            if first is None:
                continue
            record = first.record
            if not record.complete or not record.acceptances or record.acceptances[0] is not first:
                continue
            target = first.number - 1
            kept = [p for p in opener.candidates if _m110_target(p) == target]
            if kept and len(kept) != len(opener.candidates):
                opener.candidates = kept
                changed = True


def audit_log(log: Union[str, Iterable[str]]) -> AuditReport:
    """
    Audit a saved send/receive log and report only confirmed deliveries.

    Args:
        log: The saved log as a string or an iterable of lines. Received raw
            packets look like ``N7 G1 X1*102``, receipts like ``ok N7`` or
            ``ok N7 -> N7 G1 X1*102``, and contiguous stretches are closed by
            ``record: complete`` or ``record: incomplete``. Blank lines and
            lines starting with ``;`` or ``#`` are ignored.

    Returns:
        An :class:`AuditReport` with the commands certain to have been
        accepted (``delivered``), the acceptances whose original packet is
        still ambiguous together with the receipts constraining them
        (``ambiguous``), and the rejected packets (``rejected``).
    """
    packets: list[ReceivedPacket] = []
    rejected: list[ReceivedPacket] = []
    acceptances: list[_Acceptance] = []
    records: list[_Record] = []
    record = _Record()
    segment = 0
    segment_opened_by: dict[int, _Acceptance] = {}
    first_of_segment: dict[int, _Acceptance] = {}

    for event in _parse_events(log):
        if isinstance(event, ReceivedPacket):
            packets.append(event)
            if not event.checksum_ok:
                rejected.append(event)
            continue
        if isinstance(event, bool):
            record.complete = event
            records.append(record)
            record = _Record()
            continue
        receipt = event
        if receipt.raw_ref is not None:
            targets = [
                acceptance
                for acceptance in acceptances
                if len(acceptance.candidates) != 1
                and any(p.raw == receipt.raw_ref for p in acceptance.candidates)
            ]
            if targets:
                for target in targets:
                    target.candidates = [p for p in target.candidates if p.raw == receipt.raw_ref]
                    target.receipts.append(receipt)
                continue
        existing = next(
            (a for a in acceptances if a.segment == segment and a.number == receipt.number),
            None,
        )
        if existing is not None:
            existing.receipts.append(receipt)
            continue
        candidates = _dedupe(p for p in packets if p.checksum_ok and p.number == receipt.number)
        acceptance = _Acceptance(
            number=receipt.number,
            segment=segment,
            candidates=candidates,
            receipts=[receipt],
            record=record,
        )
        acceptances.append(acceptance)
        record.acceptances.append(acceptance)
        first_of_segment.setdefault(segment, acceptance)
        if candidates and all(_m110_target(p) is not None for p in candidates):
            segment += 1
            segment_opened_by[segment] = acceptance
    if record.acceptances or not records:
        records.append(record)

    _resolve(acceptances, segment_opened_by, first_of_segment)

    delivered: list[DeliveredCommand] = []
    ambiguous: list[AmbiguousAcceptance] = []
    for acceptance in acceptances:
        if len(acceptance.candidates) == 1:
            packet = acceptance.candidates[0]
            for command in packet.commands:
                delivered.append(DeliveredCommand(line=command, packet=packet, segment=acceptance.segment))
        else:
            ambiguous.append(
                AmbiguousAcceptance(
                    number=acceptance.number,
                    segment=acceptance.segment,
                    candidates=list(acceptance.candidates),
                    receipts=list(acceptance.receipts),
                )
            )
    return AuditReport(delivered=delivered, ambiguous=ambiguous, rejected=rejected)
