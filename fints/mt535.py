"""Offline MT535 holdings parsing and reconciliation.

The module is meant for locally archived MT535 fragments. It never talks to a
bank. It preserves original text, one-based line ranges and exact decimals.

A FIN is one original holding statement. A SUBBAL is a paired position section
inside it. A HOLD directly under FIN is the local-currency total; a HOLD inside
SUBBAL belongs only to that position.
"""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Optional, Tuple

FIN = "FIN"
SUBBAL = "SUBBAL"


class MT535Error(ValueError):
    """Base class for offline MT535 problems."""


class ReconciliationError(MT535Error):
    """Raised when signed evidence is internally inconsistent."""


class ValueState(str, Enum):
    """State of a HOLD value."""

    PRESENT = "present"
    NO_VALUE = "no_value"
    ABSENT = "absent"
    UNCLOSED = "unclosed"
    INVALID = "invalid"


class FindingCode(str, Enum):
    UNCLOSED_FRAGMENT = "unclosed_fragment"
    UNCLOSED_FIN = "unclosed_fin"
    UNCLOSED_SUBBAL = "unclosed_subbal"
    ORPHAN_CONTINUATION = "orphan_continuation"
    ORPHAN_FIN_CLOSE = "orphan_fin_close"
    ORPHAN_SUBBAL_OPEN = "orphan_subbal_open"
    ORPHAN_SUBBAL_CLOSE = "orphan_subbal_close"
    ORPHAN_HOLD = "orphan_hold"
    NO_FIN = "no_fin"
    DUPLICATE_HOLD = "duplicate_hold"
    DUPLICATE_POSITION = "duplicate_position"
    INVALID_VALUE = "invalid_value"
    NO_VALUE = "no_value"
    AMBIGUOUS_CORRECTION = "ambiguous_correction"
    NO_TARGET = "no_target"
    DUPLICATE_CORRECTION = "duplicate_correction"
    DUPLICATE_CORRECTION_CONFLICT = "duplicate_correction_conflict"
    RETRANSMISSION = "retransmission"
    EVIDENCE_CONFLICT = "evidence_conflict"
    RECEIPT_CONFLICT = "receipt_conflict"
    CURRENCY_MISMATCH = "currency_mismatch"
    PRODUCT_MISMATCH = "product_mismatch"
    LEVEL_MISMATCH = "level_mismatch"


@dataclass(frozen=True)
class LineRange:
    """Inclusive, one-based line range in the original fragment."""

    start: int
    end: int

    def __post_init__(self):
        if self.start < 1:
            raise ValueError("line numbers are one-based")
        if self.end < self.start:
            raise ValueError("line range ends before it starts")

    @property
    def start_line(self):
        return self.start

    @property
    def end_line(self):
        return self.end

    def __iter__(self):
        yield self.start
        yield self.end

    def contains(self, line_number):
        return self.start <= line_number <= self.end

    def as_tuple(self):
        return self.start, self.end

    def to_dict(self):
        return {"start": self.start, "end": self.end}


@dataclass(frozen=True)
class Finding:
    code: str
    message: str
    line_range: Optional[LineRange] = None
    scope: Optional[LineRange] = None

    def to_dict(self):
        return {
            "code": self.code,
            "message": self.message,
            "line_range": self.line_range.to_dict() if self.line_range else None,
            "scope": self.scope.to_dict() if self.scope else None,
        }


@dataclass(frozen=True)
class HoldValue:
    """A HOLD clause value, with the unreported and zero states kept apart."""

    raw: str
    currency: Optional[str]
    amount: Optional[Decimal]
    state: ValueState
    line_range: LineRange

    @property
    def is_present(self):
        return self.state is ValueState.PRESENT

    @property
    def is_zero(self):
        return self.state is ValueState.PRESENT and self.amount == 0

    @property
    def is_no_value(self):
        return self.state is ValueState.NO_VALUE

    @property
    def value(self):
        return self.amount

    def to_dict(self):
        return {
            "raw": self.raw,
            "currency": self.currency,
            "amount": str(self.amount) if self.amount is not None else None,
            "state": self.state.value,
            "line_range": self.line_range.to_dict(),
        }


@dataclass(frozen=True)
class Position:
    """A drawn SUBBAL position, with its own HOLD."""

    text: str
    line_range: LineRange
    identifier: Optional[str]
    order: int
    hold: Optional[HoldValue]
    closed: bool

    @property
    def position_id(self):
        return self.identifier

    @property
    def currency(self):
        return self.hold.currency if self.hold else None

    @property
    def amount(self):
        return self.hold.amount if self.hold else None

    @property
    def state(self):
        if self.hold is not None:
            return self.hold.state
        return ValueState.ABSENT

    @property
    def is_zero(self):
        return self.hold is not None and self.hold.is_zero

    @property
    def is_no_value(self):
        return self.hold is not None and self.hold.is_no_value

    def to_dict(self):
        return {
            "identifier": self.identifier,
            "order": self.order,
            "state": self.state.value,
            "currency": self.currency,
            "amount": str(self.amount) if self.amount is not None else None,
            "line_range": self.line_range.to_dict(),
            "text": self.text,
        }


@dataclass(frozen=True)
class Fin:
    """One original holding occurrence (a FIN section)."""

    text: str
    line_range: LineRange
    isin: Optional[str]
    product_code: Optional[str]
    name: Optional[str]
    hold: Optional[HoldValue]
    positions: Tuple[Position, ...]
    closed: bool
    source: Optional[str] = None
    external_id: Optional[str] = None
    occurrence_id: Optional[str] = None

    @property
    def fin_total(self):
        return self.hold

    @property
    def total(self):
        return self.hold.amount if self.hold and self.hold.is_present else None

    @property
    def total_currency(self):
        return self.hold.currency if self.hold else None

    @property
    def total_state(self):
        return self.hold.state if self.hold else ValueState.ABSENT

    @property
    def total_is_zero(self):
        return self.hold is not None and self.hold.is_zero

    @property
    def total_is_no_value(self):
        return self.hold is not None and self.hold.is_no_value

    def position(self, identifier):
        for position in self.positions:
            if position.identifier == identifier or position.position_id == identifier:
                return position
        return None

    def position_amount(self, identifier):
        position = self.position(identifier)
        return position.amount if position else None

    def position_currency(self, identifier):
        position = self.position(identifier)
        return position.currency if position else None

    def to_dict(self):
        return {
            "occurrence_id": self.occurrence_id,
            "external_id": self.external_id,
            "isin": self.isin,
            "product_code": self.product_code,
            "name": self.name,
            "total": self.hold.to_dict() if self.hold else None,
            "positions": [p.to_dict() for p in self.positions],
            "line_range": self.line_range.to_dict(),
            "closed": self.closed,
            "source": self.source,
        }


@dataclass(frozen=True)
class Fragment:
    """One parsed incoming fragment."""

    path: Optional[str]
    start_line: int
    end_line: int
    closed: bool
    terminated: bool
    fins: Tuple[Fin, ...]
    findings: Tuple[Finding, ...]
    lines: Tuple[str, ...]

    @property
    def line_range(self):
        return LineRange(self.start_line, self.end_line)

    def source_lines(self, line_range):
        if isinstance(line_range, (tuple, list)):
            line_range = LineRange(line_range[0], line_range[1])
        return tuple(self.lines[line_range.start - 1:line_range.end])

    def source_text(self, line_range):
        return "\n".join(self.source_lines(line_range))

    def fin_by_id(self, identifier):
        for fin in self.fins:
            if fin.occurrence_id == identifier or fin.external_id == identifier:
                return fin
        return None

    def to_dict(self):
        return {
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "closed": self.closed,
            "terminated": self.terminated,
            "fins": [f.to_dict() for f in self.fins],
            "findings": [f.to_dict() for f in self.findings],
        }


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

_TERMINATOR_RE = re.compile(r"^-(?:}|~)?\s*$")
_TAG_RE = re.compile(r"^:([0-9]{2}[A-Z]?):")
_IDENTIFICATION_RE = re.compile(r"^:35B:(.*)$")
_ISIN_RE = re.compile(r"ISIN\s+([^|]+)", re.I)
_EXTERNAL_ID_RE = re.compile(
    r":(?:20C|70B|70C|70D|70E)::FIN(?://|/)([^|\n]+)")
_POSITION_ID_RE = re.compile(
    r":(?:20C|70B|70C|70D|70E|95P|97A)::SUBBAL(?://|/)([^|\n]+)")


def _first_reference(text):
    value = text.split("//", 1)[0].strip()
    return value or None


def _parse_external_id(text):
    match = _EXTERNAL_ID_RE.search(text)
    return _first_reference(match.group(1)) if match else None


_DECIMAL_RE = re.compile(r"^[+-]?[0-9]+(?:[.,][0-9]+)?$")
_CURRENCY_RE = re.compile(r"^[A-Za-z]{3}")


def parse_decimal(raw):
    """Parse the MT535 decimal spelling without creating a binary float."""

    if raw is None:
        raise ValueError("decimal is missing")
    text = str(raw).strip()
    if not text or not _DECIMAL_RE.match(text):
        raise ValueError("invalid decimal: {!r}".format(raw))
    return Decimal(text.replace(",", "."))


def _is_terminator(line):
    return bool(_TERMINATOR_RE.match(line))


def _termination_at(lines, index):
    """True when ``lines[index]`` is a standalone end of message.

    A standalone dash inside a long product name is not the end marker; only a
    line made up solely of ``-`` (or ``-}`` / ``-~``) terminates the fragment.
    """

    if not _is_terminator(lines[index]):
        return False
    return True


def _tag(text):
    match = _TAG_RE.match(text)
    return match.group(1) if match else None


def _reference(text):
    if text.startswith(":16R:"):
        value = text[len(":16R:"):]
    elif text.startswith(":16S:"):
        value = text[len(":16S:"):]
    else:
        return None
    return re.split(r"[:/]", value, 1)[0].strip()


def parse_hold(text, line_range):
    """Parse a HOLD clause.

    ``USD0,00`` is a present zero; ``USD`` alone is NO_VALUE.  The two are not
    interchangeable.
    """

    candidate = text
    if candidate.startswith(":19A::HOLD//"):
        payload = candidate[len(":19A::HOLD//"):]
    elif candidate.startswith(":19A::HOLD/"):
        payload = candidate[len(":19A::HOLD/"):]
    elif candidate.startswith(":19A:"):
        payload = candidate[len(":19A:"):]
    else:
        payload = candidate
    payload = payload.strip()
    currency = None
    amount_text = payload
    match = _CURRENCY_RE.match(payload)
    if match:
        currency = match.group(0)
        amount_text = payload[len(currency):].strip()
    if not amount_text:
        return HoldValue(payload, currency, None, ValueState.NO_VALUE, line_range)
    if not _DECIMAL_RE.match(amount_text):
        return HoldValue(payload, currency, None, ValueState.INVALID, line_range)
    try:
        amount = parse_decimal(amount_text)
    except ValueError:
        return HoldValue(payload, currency, None, ValueState.INVALID, line_range)
    return HoldValue(payload, currency, amount, ValueState.PRESENT, line_range)


def parse_identification(text):
    """Extract ISIN, product code and name from a 35B clause."""

    raw = text
    match = _IDENTIFICATION_RE.match(raw)
    if match:
        raw = match.group(1)
    raw = raw.strip()
    isin = None
    isin_match = _ISIN_RE.search(raw)
    if isin_match:
        isin = isin_match.group(1).strip()
    parts = [part.strip() for part in raw.split("|")]
    product_code = parts[1] if len(parts) > 1 else None
    if len(parts) > 2:
        name = "|".join(parts[2:])
    elif parts:
        name = parts[-1]
    else:
        name = None
    return isin, product_code, name


def _parse_fin_or_position_reference(text):
    match = re.match(
        r"^:(?:20C|70B|70C|70D|70E|95P|97A)::?(FIN|SUBBAL)(?://|/)([^|\n]+)",
        text,
    )
    if not match:
        return None, None
    kind = match.group(1)
    raw = match.group(2).strip()
    if "//" in raw:
        raw = raw.split("//", 1)[0].strip()
    return kind, raw


def _parse_subbal_opening_id(text):
    match = re.match(r"^:16R:SUBBAL(?://|/)([^\n]+)$", text)
    if match:
        return _first_reference(match.group(1))
    return None


def _clause_occurrence_id(source, line_range, external_id=None):
    if external_id:
        return external_id
    prefix = source or "<memory>"
    return "{}#FIN[{}-{}]".format(prefix, line_range.start, line_range.end)


class MT535Parser:
    """Parse MT535 text into immutable FIN and Position records."""

    def parse_text(self, text, path=None):
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        return self.parse_lines(text.splitlines(), path=path)

    def parse_file(self, filename):
        with open(filename, "r", encoding="utf-8", errors="replace") as handle:
            return self.parse_text(handle.read(), path=str(filename))

    def parse_lines(self, lines, path=None):
        lines = [line.rstrip("\r\n") for line in lines]
        clauses, findings, terminated = self._collect_clauses(lines)
        return self._build_fragment(lines, clauses, findings, terminated, path)

    def _collect_clauses(self, lines):
        clauses = []
        findings = []
        terminated = False
        i = 0
        while i < len(lines):
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            if _is_terminator(line):
                terminated = True
                i += 1
                break
            if line.startswith(":"):
                start = i + 1
                parts = [line]
                i += 1
                while i < len(lines):
                    nxt = lines[i]
                    if not nxt.strip():
                        i += 1
                        continue
                    if _is_terminator(nxt):
                        terminated = True
                        break
                    if nxt.startswith(":"):
                        break
                    if _termination_at(lines, i):
                        terminated = True
                        break
                    parts.append(nxt)
                    i += 1
                clauses.append(("|".join(parts), LineRange(start, i)))
                if terminated:
                    break
                continue
            findings.append(Finding(
                FindingCode.ORPHAN_CONTINUATION.value,
                "line outside a clause: {!r}".format(line),
                LineRange(i + 1, i + 1),
            ))
            i += 1
        return clauses, findings, terminated

    def _build_fragment(self, lines, clauses, findings, terminated, path):
        fins = []
        current_fin = None
        current_position = None
        fin_index = 0
        position_index = 0
        for text, line_range in clauses:
            tag = _tag(text)
            if tag == "16R" and _reference(text) == FIN:
                if current_fin is not None and not current_fin["closed"]:
                    if current_position is not None and not current_position["closed"]:
                        findings.append(Finding(
                            FindingCode.UNCLOSED_SUBBAL.value,
                            "SUBBAL is not closed before the next FIN",
                            LineRange(current_position["line_range"].start, line_range.start - 1),
                            current_position["line_range"],
                        ))
                    fins.append(current_fin)
                    findings.append(Finding(
                        FindingCode.UNCLOSED_FIN.value,
                        "FIN is not closed before the next FIN",
                        current_fin["line_range"],
                        current_fin["line_range"],
                    ))
                    current_fin = None
                    current_position = None
                fin_index += 1
                position_index = 0
                current_fin = {
                    "text": text,
                    "line_range": line_range,
                    "isin": None,
                    "product_code": None,
                    "name": None,
                    "hold": None,
                    "positions": [],
                    "closed": False,
                    "external_id": _parse_external_id(text),
                }
                continue
            if tag == "16S" and _reference(text) == FIN:
                if current_fin is None:
                    findings.append(Finding(
                        FindingCode.ORPHAN_FIN_CLOSE.value,
                        "FIN close without an open FIN",
                        line_range,
                    ))
                    continue
                if current_position is not None and not current_position["closed"]:
                    findings.append(Finding(
                        FindingCode.UNCLOSED_SUBBAL.value,
                        "SUBBAL is not closed before FIN close",
                        LineRange(current_position["line_range"].start, line_range.start - 1),
                        current_position["line_range"],
                    ))
                current_fin["closed"] = True
                current_fin["line_range"] = LineRange(
                    current_fin["line_range"].start, line_range.end)
                current_fin["text"] = "{}\n{}".format(current_fin["text"], text)
                fins.append(current_fin)
                current_fin = None
                current_position = None
                continue
            if tag == "16R" and _reference(text) == SUBBAL:
                if current_fin is None:
                    findings.append(Finding(
                        FindingCode.ORPHAN_SUBBAL_OPEN.value,
                        "SUBBAL outside a FIN",
                        line_range,
                    ))
                    continue
                if current_position is not None and not current_position["closed"]:
                    findings.append(Finding(
                        FindingCode.UNCLOSED_SUBBAL.value,
                        "SUBBAL is not closed before the next SUBBAL",
                        LineRange(current_position["line_range"].start, line_range.end),
                        current_position["line_range"],
                    ))
                position_index += 1
                current_position = {
                    "text": text,
                    "line_range": line_range,
                    "identifier": _parse_subbal_opening_id(text),
                    "order": position_index,
                    "hold": None,
                    "closed": False,
                }
                current_fin["positions"].append(current_position)
                current_fin["text"] = "{}\n{}".format(current_fin["text"], text)
                continue
            if tag == "16S" and _reference(text) == SUBBAL:
                if current_position is None:
                    findings.append(Finding(
                        FindingCode.ORPHAN_SUBBAL_CLOSE.value,
                        "SUBBAL close without an open SUBBAL",
                        line_range,
                    ))
                    continue
                current_position["closed"] = True
                current_position["line_range"] = LineRange(
                    current_position["line_range"].start, line_range.end)
                current_position["text"] = "{}\n{}".format(
                    current_position["text"], text)
                if current_fin is not None:
                    current_fin["text"] = "{}\n{}".format(
                        current_fin["text"], text)
                current_position = None
                continue
            if current_fin is None:
                if tag == "19A":
                    findings.append(Finding(
                        FindingCode.ORPHAN_HOLD.value,
                        "HOLD outside a FIN",
                        line_range,
                    ))
                continue
            current_fin["text"] = "{}\n{}".format(current_fin["text"], text)
            ref_kind, reference = _parse_fin_or_position_reference(text)
            if reference:
                if ref_kind == "SUBBAL" and current_position is not None:
                    if current_position["identifier"] is None:
                        current_position["identifier"] = reference
                        current_position["text"] = "{}\n{}".format(
                            current_position["text"], text)
                        continue
                elif ref_kind == "FIN" and current_fin["external_id"] is None:
                    current_fin["external_id"] = reference
                    continue
            if tag == "35B":
                isin, product_code, name = parse_identification(text)
                current_fin["isin"] = isin
                current_fin["product_code"] = product_code
                current_fin["name"] = name
                continue
            if tag == "19A":
                hold = parse_hold(text, line_range)
                if hold.state is ValueState.INVALID:
                    findings.append(Finding(
                        FindingCode.INVALID_VALUE.value,
                        "invalid HOLD value: {!r}".format(text),
                        line_range,
                        current_fin["line_range"],
                    ))
                if hold.state is ValueState.NO_VALUE:
                    findings.append(Finding(
                        FindingCode.NO_VALUE.value,
                        "HOLD clause has no reported amount",
                        line_range,
                        current_fin["line_range"],
                    ))
                if current_position is not None:
                    if current_position["hold"] is not None:
                        findings.append(Finding(
                            FindingCode.DUPLICATE_POSITION.value,
                            "more than one HOLD in SUBBAL",
                            line_range,
                            current_position["line_range"],
                        ))
                    current_position["hold"] = hold
                    current_position["text"] = "{}\n{}".format(
                        current_position["text"], text)
                else:
                    if current_fin["hold"] is not None:
                        findings.append(Finding(
                            FindingCode.DUPLICATE_HOLD.value,
                            "more than one FIN-level HOLD",
                            line_range,
                            current_fin["line_range"],
                        ))
                    current_fin["hold"] = hold
                continue
            if tag == "86":
                if current_position is not None:
                    current_position["text"] = "{}\n{}".format(
                        current_position["text"], text)
                elif current_fin["name"] is None:
                    current_fin["name"] = text
                continue
            if current_position is not None:
                current_position["text"] = "{}\n{}".format(
                    current_position["text"], text)
            elif current_fin["name"] is None:
                current_fin["name"] = text
        if current_fin is not None:
            if not current_fin["closed"]:
                findings.append(Finding(
                    FindingCode.UNCLOSED_FIN.value,
                    "FIN has no closing 16S",
                    current_fin["line_range"],
                    current_fin["line_range"],
                ))
            if current_position is not None and not current_position["closed"]:
                findings.append(Finding(
                    FindingCode.UNCLOSED_SUBBAL.value,
                    "SUBBAL has no closing 16S",
                    current_position["line_range"],
                    current_position["line_range"],
                ))
            fins.append(current_fin)
        fins = [self._freeze_fin(fin, path) for fin in fins]
        if not fins:
            findings.append(Finding(
                FindingCode.NO_FIN.value,
                "fragment contains no FIN",
                LineRange(1, max(1, len(lines))),
            ))
        return Fragment(
            path=path,
            start_line=1,
            end_line=max(1, len(lines)),
            closed=not any(f.code.startswith("unclosed") for f in findings),
            terminated=terminated,
            fins=tuple(fins),
            findings=tuple(findings),
            lines=tuple(lines),
        )

    def _freeze_fin(self, data, path):
        positions = []
        for position in data["positions"]:
            positions.append(Position(
                text=position["text"],
                line_range=position["line_range"],
                identifier=position["identifier"],
                order=position["order"],
                hold=position["hold"],
                closed=position["closed"],
            ))
        occurrence_id = _clause_occurrence_id(
            path, data["line_range"], data["external_id"])
        return Fin(
            text=data["text"],
            line_range=data["line_range"],
            isin=data["isin"],
            product_code=data["product_code"],
            name=data["name"],
            hold=data["hold"],
            positions=tuple(positions),
            closed=data["closed"],
            source=path,
            external_id=data["external_id"],
            occurrence_id=occurrence_id,
        )


def parse_mt535(text, path=None):
    """Parse MT535 text into a Fragment."""

    return MT535Parser().parse_text(text, path=path)


def parse_mt535_file(filename):
    """Parse a local MT535 archive file."""

    return MT535Parser().parse_file(filename)


# ---------------------------------------------------------------------------
# Signed versions, corrections and offline reconciliation
# ---------------------------------------------------------------------------

def _norm_level(level):
    if level is None:
        return None
    value = str(getattr(level, "value", level)).strip().lower()
    if value in ("fin", "total", "holding", "hold", "master", "statement", "ebene1", "level1", "1"):
        return "FIN"
    if value in ("subbal", "position", "pos", "custody", "seat", "sub", "ebene2", "level2", "2"):
        return "SUBBAL"
    return str(level).strip().upper()


def _norm_currency(currency):
    if currency is None:
        return None
    return str(currency).strip()


def _now():
    return datetime.now()


@dataclass(frozen=True)
class Evidence:
    """A pointer to the original occurrence a correction refers to."""

    kind: str
    target: str
    source: Optional[str] = None

    def to_dict(self):
        return {"kind": self.kind, "target": self.target, "source": self.source}


@dataclass(frozen=True)
class Correction:
    """An upstream correction (补单).

    ``amount=None`` means the correction carries no reported amount, which is
    deliberately different from an explicit zero.  A correction is applied only
    if it is confirmed and its evidence can be tied to an original occurrence.
    """

    correction_id: str
    level: str
    currency: Optional[str] = None
    amount: Optional[Decimal] = None
    raw_amount: Optional[str] = None
    isin: Optional[str] = None
    product_code: Optional[str] = None
    position_id: Optional[str] = None
    target: Optional[str] = None
    evidence: Tuple[Any, ...] = ()
    candidates: Tuple[str, ...] = ()
    approved_level: Optional[str] = None
    confirmed: bool = True
    effective_at: Optional[datetime] = None
    source: Optional[str] = None
    correction_number: Optional[str] = None
    note: Optional[str] = None

    def __post_init__(self):
        if self.correction_number is not None and self.correction_id is None:
            object.__setattr__(self, "correction_id", str(self.correction_number))
        if self.level is None and self.approved_level is not None:
            object.__setattr__(self, "level", self.approved_level)
        if self.amount is not None and not isinstance(self.amount, Decimal):
            object.__setattr__(self, "amount", parse_decimal(self.amount))

    @property
    def is_zero(self):
        return self.amount is not None and self.amount == 0

    @property
    def is_no_value(self):
        return self.amount is None

    def hold_value(self, line_range):
        if self.amount is None:
            return HoldValue(self.raw_amount or "", _norm_currency(self.currency),
                             None, ValueState.NO_VALUE, line_range)
        return HoldValue(self.raw_amount or str(self.amount),
                         _norm_currency(self.currency), self.amount,
                         ValueState.PRESENT, line_range)

    def to_dict(self):
        return {
            "correction_id": self.correction_id,
            "level": _norm_level(self.level),
            "currency": self.currency,
            "amount": str(self.amount) if self.amount is not None else None,
            "raw_amount": self.raw_amount,
            "isin": self.isin,
            "product_code": self.product_code,
            "position_id": self.position_id,
            "target": self.target,
            "evidence": [e.to_dict() if isinstance(e, Evidence) else str(e)
                         for e in self.evidence],
            "candidates": list(self.candidates),
            "approved_level": _norm_level(self.approved_level),
            "confirmed": self.confirmed,
            "effective_at": self.effective_at.isoformat() if self.effective_at else None,
            "source": self.source,
            "note": self.note,
        }


# Convenience constructors.  They also make the intent visible in callers.
def total_correction(correction_id, amount=None, currency=None, **kwargs):
    kwargs.setdefault("level", "FIN")
    return Correction(correction_id=correction_id, amount=amount, currency=currency, **kwargs)


def position_correction(correction_id, position_id, amount=None, currency=None, **kwargs):
    kwargs.setdefault("level", "SUBBAL")
    kwargs.setdefault("position_id", position_id)
    return Correction(correction_id=correction_id, amount=amount, currency=currency, **kwargs)


@dataclass(frozen=True)
class CorrectionDecision:
    """Outcome of submitting one correction."""

    correction_id: str
    applied: bool
    retransmission: bool
    target_occurrence: Optional[str]
    target_position: Optional[str]
    level: Optional[str]
    amount: Optional[Decimal]
    currency: Optional[str]
    findings: Tuple[Finding, ...] = ()
    effective_at: Optional[datetime] = None
    sequence: Optional[int] = None

    @property
    def target(self):
        if self.target_position:
            return "{}:{}".format(self.target_occurrence, self.target_position)
        return self.target_occurrence

    def to_dict(self):
        return {
            "correction_id": self.correction_id,
            "applied": self.applied,
            "retransmission": self.retransmission,
            "target_occurrence": self.target_occurrence,
            "target_position": self.target_position,
            "level": self.level,
            "amount": str(self.amount) if self.amount is not None else None,
            "currency": self.currency,
            "effective_at": self.effective_at.isoformat() if self.effective_at else None,
            "sequence": self.sequence,
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass(frozen=True)
class SignedVersion:
    """An immutable, signed holdings table.

    The version stores the original Fin objects (and therefore their true
    FIN/SUBBAL line ranges).  Corrections are never written into this object.
    """

    version_id: str
    signed_at: datetime
    sequence: int
    fragments: Tuple[Fragment, ...]
    fins: Tuple[Fin, ...]
    label: Optional[str] = None

    def fin(self, reference):
        ref = str(reference)
        for fin in self.fins:
            if fin.external_id == ref or fin.occurrence_id == ref:
                return fin
        return None

    def occurrence(self, reference):
        return self.fin(reference)

    def total_table(self):
        return MappingProxyType({
            (fin.external_id or fin.occurrence_id): fin.hold
            for fin in self.fins
        })

    def position_table(self):
        table = {}
        for fin in self.fins:
            origin = fin.external_id or fin.occurrence_id
            for position in fin.positions:
                key = (origin, position.identifier or str(position.order))
                table[key] = position
        return MappingProxyType(table)

    def reopen(self):
        """Return original holdings, positions and true source line ranges."""

        return ReopenedVersion(self)

    def to_dict(self):
        return {
            "version_id": self.version_id,
            "label": self.label,
            "signed_at": self.signed_at.isoformat(),
            "sequence": self.sequence,
            "fins": [fin.to_dict() for fin in self.fins],
            "fragments": [frag.to_dict() for frag in self.fragments],
        }


@dataclass(frozen=True)
class ReopenedPosition:
    occurrence_id: str
    position_id: Optional[str]
    order: int
    line_range: LineRange
    source_text: str
    hold: Optional[HoldValue]

    @property
    def state(self):
        return self.hold.state if self.hold else ValueState.ABSENT

    @property
    def amount(self):
        return self.hold.amount if self.hold else None

    @property
    def currency(self):
        return self.hold.currency if self.hold else None


@dataclass(frozen=True)
class ReopenedFin:
    occurrence_id: str
    external_id: Optional[str]
    isin: Optional[str]
    product_code: Optional[str]
    name: Optional[str]
    line_range: LineRange
    source_text: str
    hold: Optional[HoldValue]
    positions: Tuple[ReopenedPosition, ...]
    closed: bool
    version_id: str

    @property
    def fin_line_range(self):
        return self.line_range

    @property
    def subbal_line_ranges(self):
        return tuple(p.line_range for p in self.positions)

    @property
    def total(self):
        return self.hold.amount if self.hold and self.hold.is_present else None

    @property
    def total_currency(self):
        return self.hold.currency if self.hold else None

    @property
    def total_state(self):
        return self.hold.state if self.hold else ValueState.ABSENT


@dataclass(frozen=True)
class ReopenedVersion:
    version: SignedVersion
    fins: Tuple[ReopenedFin, ...]

    def __init__(self, version):
        object.__setattr__(self, "version", version)
        reopened = []
        for fin in version.fins:
            source = ""
            for fragment in version.fragments:
                if fragment.path == fin.source or fragment.fin_by_id(fin.occurrence_id):
                    source = fragment.source_text(fin.line_range)
                    break
            positions = tuple(ReopenedPosition(
                occurrence_id=fin.occurrence_id,
                position_id=p.identifier,
                order=p.order,
                line_range=p.line_range,
                source_text=_source_for_fin(fin, version, p.line_range),
                hold=p.hold,
            ) for p in fin.positions)
            reopened.append(ReopenedFin(
                occurrence_id=fin.occurrence_id,
                external_id=fin.external_id,
                isin=fin.isin,
                product_code=fin.product_code,
                name=fin.name,
                line_range=fin.line_range,
                source_text=source,
                hold=fin.hold,
                positions=positions,
                closed=fin.closed,
                version_id=version.version_id,
            ))
        object.__setattr__(self, "fins", tuple(reopened))

    @property
    def holdings(self):
        return self.fins

    @property
    def positions(self):
        return tuple(p for fin in self.fins for p in fin.positions)

    def to_dict(self):
        return {
            "version_id": self.version.version_id,
            "label": self.version.label,
            "signed_at": self.version.signed_at.isoformat(),
            "fins": [
                {
                    "occurrence_id": fin.occurrence_id,
                    "external_id": fin.external_id,
                    "isin": fin.isin,
                    "product_code": fin.product_code,
                    "name": fin.name,
                    "line_range": fin.line_range.to_dict(),
                    "source_text": fin.source_text,
                    "hold": fin.hold.to_dict() if fin.hold else None,
                    "positions": [
                        {
                            "position_id": p.position_id,
                            "line_range": p.line_range.to_dict(),
                            "source_text": p.source_text,
                            "hold": p.hold.to_dict() if p.hold else None,
                        } for p in fin.positions
                    ],
                } for fin in self.fins
            ],
        }


def _source_for_fin(fin, version, line_range):
    for fragment in version.fragments:
        if fragment.path == fin.source or fragment.fin_by_id(fin.occurrence_id):
            return fragment.source_text(line_range)
    return ""


@dataclass(frozen=True)
class EffectivePosition:
    occurrence_id: str
    position_id: Optional[str]
    currency: Optional[str]
    amount: Optional[Decimal]
    state: ValueState
    line_range: LineRange
    original: Optional[Position] = None
    corrections: Tuple[str, ...] = ()

    @property
    def is_zero(self):
        return self.state is ValueState.PRESENT and self.amount == 0

    def to_dict(self):
        return {
            "occurrence_id": self.occurrence_id,
            "position_id": self.position_id,
            "currency": self.currency,
            "amount": str(self.amount) if self.amount is not None else None,
            "state": self.state.value,
            "line_range": self.line_range.to_dict(),
            "corrections": list(self.corrections),
        }


@dataclass(frozen=True)
class EffectiveFin:
    occurrence_id: str
    external_id: Optional[str]
    isin: Optional[str]
    product_code: Optional[str]
    name: Optional[str]
    total: Optional[Decimal]
    total_currency: Optional[str]
    total_state: ValueState
    positions: Tuple[EffectivePosition, ...]
    corrections: Tuple[str, ...]
    original: Fin

    @property
    def total_is_zero(self):
        return self.total_state is ValueState.PRESENT and self.total == 0

    def position(self, position_id):
        for position in self.positions:
            if position.position_id == position_id:
                return position
        return None

    def to_dict(self):
        return {
            "occurrence_id": self.occurrence_id,
            "external_id": self.external_id,
            "isin": self.isin,
            "product_code": self.product_code,
            "name": self.name,
            "total": str(self.total) if self.total is not None else None,
            "total_currency": self.total_currency,
            "total_state": self.total_state.value,
            "positions": [p.to_dict() for p in self.positions],
            "corrections": list(self.corrections),
        }


@dataclass(frozen=True)
class EffectiveHoldings:
    fins: Tuple[EffectiveFin, ...]
    corrections: Tuple[CorrectionDecision, ...]

    def fin(self, reference):
        ref = str(reference)
        for fin in self.fins:
            if fin.external_id == ref or fin.occurrence_id == ref:
                return fin
        return None

    def position(self, occurrence, position_id):
        fin = self.fin(occurrence)
        return fin.position(position_id) if fin else None

    def to_dict(self):
        return {
            "fins": [f.to_dict() for f in self.fins],
            "corrections": [c.to_dict() for c in self.corrections],
        }


@dataclass(frozen=True)
class Receipt:
    """An old returned/signed table to be checked against effective holdings."""

    receipt_id: str
    signed_at: Optional[datetime] = None
    values: Any = ()
    source: Optional[str] = None
    superseded_after: Optional[str] = None

    @classmethod
    def from_mapping(cls, receipt_id, signed_at, values, source=None,
                     superseded_after=None):
        items = []
        for key, value in values.items():
            if isinstance(key, (tuple, list)) and len(key) == 2:
                position = str(key[1]) if key[1] not in (None, "") else None
                items.append((str(key[0]), position, value))
            else:
                items.append((str(key), None, value))
        return cls(receipt_id=receipt_id, signed_at=signed_at,
                   values=tuple(items), source=source,
                   superseded_after=superseded_after)

    @classmethod
    def table(cls, receipt_id, totals=None, positions=None, signed_at=None,
              source=None, superseded_after=None):
        """Build a receipt from a total table plus a position table."""

        values = []
        for key, value in (totals or {}).items():
            if isinstance(key, (tuple, list)):
                occurrence, position = key
            else:
                occurrence, position = key, None
            values.append((str(occurrence), position, value))
        for key, value in (positions or {}).items():
            if isinstance(key, (tuple, list)):
                occurrence, position = key
            else:
                occurrence, position = key, None
            values.append((str(occurrence), position, value))
        return cls(receipt_id=receipt_id, signed_at=signed_at,
                   values=tuple(values), source=source,
                   superseded_after=superseded_after)


@dataclass(frozen=True)
class ReceiptCheck:
    receipt_id: str
    ok: bool
    findings: Tuple[Finding, ...] = ()

    def to_dict(self):
        return {
            "receipt_id": self.receipt_id,
            "ok": self.ok,
            "findings": [f.to_dict() for f in self.findings],
        }


def _coerce_amount(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, HoldValue):
        return value.amount
    return parse_decimal(value)


def _split_ref(ref):
    """Split an evidence reference into occurrence and optional position."""

    ref = str(ref).strip()
    if "::" in ref:
        left, right = ref.split("::", 1)
        if left and right:
            return left, right
    if "#" in ref:
        left, right = ref.split("#", 1)
        if left and right:
            return left, right
    if ":" in ref:
        left, right = ref.split(":", 1)
        if left and right and "/" not in left:
            return left, right
    return ref, None


class HoldingsReconciler:
    """Offline ledger for signed MT535 versions and upstream corrections."""

    def __init__(self):
        self._versions = []
        self._sequence = 0
        self._decisions = []
        self._corrections_by_id = {}
        self._receipt_checks = []
        self._findings = []
        self._pending_fragments = []

    @property
    def versions(self):
        return tuple(self._versions)

    @property
    def corrections(self):
        return tuple(self._decisions)

    @property
    def findings(self):
        return tuple(self._findings)

    def _next_sequence(self):
        self._sequence += 1
        return self._sequence

    def add_fragment(self, fragment_or_text=None, version_id=None, signed_at=None,
                     label=None, path=None):
        if fragment_or_text is None:
            if path is None:
                raise MT535Error("provide a fragment, text, or path")
            fragment = parse_mt535_file(path)
        elif isinstance(fragment_or_text, Fragment):
            fragment = fragment_or_text
        else:
            fragment = parse_mt535(fragment_or_text, path=path)
        if not fragment.closed:
            # An unclosed fragment stays visible for review, but it is not a
            # signed version until the caller explicitly resolves it.
            self._pending_fragments.append(fragment)
            self._findings.extend(fragment.findings)
            return None
        version_id = version_id or "v{}".format(len(self._versions) + 1)
        if any(v.version_id == version_id for v in self._versions):
            raise ReconciliationError("duplicate version id {!r}".format(version_id))
        fins = []
        seen = {}
        for fragment_fin in fragment.fins:
            key = fragment_fin.external_id or fragment_fin.occurrence_id
            if key in seen:
                previous = seen[key]
                if _fin_signature(previous) != _fin_signature(fragment_fin):
                    self._findings.append(Finding(
                        FindingCode.EVIDENCE_CONFLICT.value,
                        "duplicate occurrence with different values: {}".format(key),
                        fragment_fin.line_range,
                        fragment_fin.line_range,
                    ))
                continue
            seen[key] = fragment_fin
            fins.append(fragment_fin)
        self._sequence += 1
        version = SignedVersion(
            version_id=version_id,
            signed_at=signed_at or _now(),
            sequence=self._sequence,
            fragments=(fragment,),
            fins=tuple(fins),
            label=label or version_id,
        )
        self._versions.append(version)
        self._findings.extend(fragment.findings)
        return version

    def sign(self, fragment_or_text=None, version_id=None, signed_at=None,
             label=None, path=None):
        return self.add_fragment(fragment_or_text, version_id=version_id,
                                 signed_at=signed_at, label=label, path=path)

    def sign_many(self, entries):
        versions = []
        for entry in entries:
            if isinstance(entry, dict):
                versions.append(self.sign(**entry))
            else:
                versions.append(self.sign(entry))
        return tuple(versions)

    def version(self, version_id):
        for version in self._versions:
            if version.version_id == version_id:
                return version
        return None

    def reopen(self, version_id):
        version = self.version(version_id)
        if version is None:
            raise KeyError("unknown signed version {!r}".format(version_id))
        return version.reopen()

    def reopen_all(self):
        return tuple(v.reopen() for v in self._versions)

    def _all_occurrences(self):
        """Return the latest merged state per occurrence.

        A later fragment may reissue only one SUBBAL seat. Such a fragment does
        not carry a FIN-level HOLD and must not erase the earlier reported
        total. Each reported field therefore carries forward until a later
        fragment explicitly reports that field again.
        """

        occurrences = {}
        keys = []
        for version in self._versions:
            for fin in version.fins:
                key = fin.external_id or fin.occurrence_id
                if key not in keys:
                    keys.append(key)
        for key in keys:
            observations = []
            for version in self._versions:
                fin = version.fin(key)
                if fin is not None:
                    observations.append((version, fin))
            if observations:
                observations.sort(key=lambda pair: pair[0].sequence)
                merged = _merge_observations([fin for _, fin in observations])
                # The occurrence baseline is where the FIN was originally
                # reported, not where it was last carried forward.
                first = observations[0][0]
                occurrences[key] = (first, merged)
        return occurrences

    def _observation_as_of(self, occurrence, sequence):
        observations = []
        for version in self._versions:
            if version.sequence > sequence:
                continue
            fin = version.fin(occurrence)
            if fin is not None:
                observations.append(fin)
        if not observations:
            return None
        return _merge_observations(observations)

    def _baseline(self, occurrence, before_sequence=None):
        state = self._observation_as_of(occurrence, before_sequence) \
            if before_sequence is not None else \
            self._all_occurrences().get(occurrence, (None, None))[1]
        if state is None:
            return None, None
        version = None
        for candidate in self._versions:
            if before_sequence is not None and candidate.sequence > before_sequence:
                continue
            if candidate.fin(occurrence) is not None:
                version = candidate
        return version, state

    def _later_observations(self, occurrence, baseline_version):
        """Return later signed tables that actually re-report the occurrence.

        A version that merely carries the occurrence forward must not count as
        fresh corroboration; only a version containing the occurrence again
        does.
        """

        observations = []
        for version in self._versions:
            if version.sequence <= baseline_version.sequence:
                continue
            fin = version.fin(occurrence)
            if fin is not None:
                observations.append((version, fin))
        return observations

    def _find_targets(self, correction, sequence, effective_at):
        occurrences = self._all_occurrences()
        evidence_refs = []
        if correction.target:
            evidence_refs.append(str(correction.target))
        for item in correction.evidence:
            if isinstance(item, Evidence):
                evidence_refs.append(str(item.target))
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                evidence_refs.append(str(item[1]))
            elif item is not None:
                evidence_refs.append(str(item))
        # Direct evidence wins, but it is still checked against the signed
        # product/level tables below.
        for ref in evidence_refs:
            occurrence_ref, position_ref = _split_ref(ref)
            if occurrence_ref in occurrences:
                if position_ref is None and correction.position_id:
                    position_ref = correction.position_id
                return occurrence_ref, position_ref, True
            for key, (version, fin) in occurrences.items():
                if occurrence_ref == key or occurrence_ref == fin.occurrence_id:
                    return key, position_ref or correction.position_id, True
        # No direct evidence: gather candidates by exact product identity.
        candidates = []
        for key, (version, fin) in occurrences.items():
            if not self._product_matches(fin, correction):
                continue
            if _norm_level(correction.level) == "SUBBAL":
                position_id = correction.position_id
                if position_id is not None and fin.position(position_id) is None:
                    continue
            candidates.append((key, fin, version))
        if correction.candidates:
            allowed = {str(c) for c in correction.candidates}
            candidates = [c for c in candidates if c[0] in allowed or
                          c[1].occurrence_id in allowed or
                          (c[0] + ":" + str(correction.position_id or "")).rstrip(":") in allowed]
        if len(candidates) == 1:
            key, fin, version = candidates[0]
            return key, correction.position_id if _norm_level(correction.level) == "SUBBAL" else None, False
        # Use other signed observations to eliminate a candidate whose old
        # value is corroborated after this correction.  This is the "signed A
        # is still 60" rule.  Currency alone is never enough.
        viable = []
        for key, fin, version in candidates:
            later = self._later_observations(key, version)
            changed = False
            confirmed_new = False
            for later_version, later_state in later:
                value = _observed_value(later_state, correction)
                if value is None:
                    continue
                if value[1] == correction.amount:
                    confirmed_new = True
                else:
                    changed = True
            if changed and not confirmed_new and later:
                # The original occurrence was observed after the correction
                # and still carries the old value.
                continue
            viable.append((key, fin, version))
        if len(viable) == 1:
            key, fin, version = viable[0]
            return key, correction.position_id if _norm_level(correction.level) == "SUBBAL" else None, False
        self._findings.append(Finding(
            FindingCode.AMBIGUOUS_CORRECTION.value,
            "correction {} has no evidence selecting one original occurrence".format(
                correction.correction_id),
            None,
            None,
        ))
        return None, None, False

    @staticmethod
    def _product_matches(fin, correction):
        if correction.isin and fin.isin and correction.isin != fin.isin:
            return False
        if correction.product_code and fin.product_code and \
                correction.product_code != fin.product_code:
            return False
        if correction.isin or correction.product_code:
            return True
        return True

    def _level_matches(self, correction, target_fin, target_position):
        level = _norm_level(correction.level)
        approved = _norm_level(correction.approved_level)
        if approved and approved != level:
            return False, Finding(
                FindingCode.LEVEL_MISMATCH.value,
                "approved level {} does not match correction level {}".format(
                    approved, level),
            )
        if level == "SUBBAL":
            if target_position is None:
                return False, Finding(
                    FindingCode.LEVEL_MISMATCH.value,
                    "position correction has no position id",
                )
            if target_fin.position(target_position) is None:
                return False, Finding(
                    FindingCode.NO_TARGET.value,
                    "position {} does not exist on {}".format(
                        target_position, target_fin.external_id or target_fin.occurrence_id),
                )
        elif level == "FIN":
            if target_position is not None:
                return False, Finding(
                    FindingCode.LEVEL_MISMATCH.value,
                    "total correction cannot target position {}".format(target_position),
                )
        else:
            return False, Finding(
                FindingCode.LEVEL_MISMATCH.value,
                "unknown correction level {!r}".format(correction.level),
            )
        return True, None

    def submit(self, correction):
        """Submit a correction; duplicate correction numbers count once."""

        correction_id = str(correction.correction_id)
        previous = self._corrections_by_id.get(correction_id)
        if previous is None:
            previous = next(
                (item for item in self._decisions
                 if item.correction_id == correction_id), None)
        if isinstance(previous, tuple):
            previous_correction, previous_decision = previous
        elif previous is not None:
            previous_correction, previous_decision = correction, previous
        else:
            previous_correction = None
            previous_decision = None
        if previous_correction is not None:
            if _correction_signature(previous_correction) == _correction_signature(correction):
                decision = replace(
                    previous_decision,
                    retransmission=True,
                )
                # A re-report of the same correction number is one correction.
                # The repeat is noted for audit, but it is not a contradiction.
                self._decisions.append(decision)
                return decision
            self._findings.append(Finding(
                FindingCode.DUPLICATE_CORRECTION_CONFLICT.value,
                "correction {} was resent with different content".format(correction_id),
            ))
            decision = CorrectionDecision(
                correction_id=correction_id, applied=False, retransmission=True,
                target_occurrence=None, target_position=None,
                level=_norm_level(correction.level), amount=correction.amount,
                currency=correction.currency,
                findings=(Finding(
                    FindingCode.DUPLICATE_CORRECTION_CONFLICT.value,
                    "same correction number with different content",
                ),),
            )
            self._decisions.append(decision)
            return decision

        sequence = self._next_sequence()
        effective_at = correction.effective_at or _now()
        findings = []
        if not correction.confirmed:
            findings.append(Finding(
                FindingCode.NO_TARGET.value,
                "correction {} is not confirmed".format(correction_id),
            ))
            decision = CorrectionDecision(
                correction_id=correction_id, applied=False, retransmission=False,
                target_occurrence=None, target_position=None,
                level=_norm_level(correction.level), amount=correction.amount,
                currency=correction.currency, findings=tuple(findings),
                effective_at=effective_at, sequence=sequence,
            )
            self._decisions.append(decision)
            return decision

        occurrence, position_id, explicit = self._find_targets(
            correction, sequence, effective_at)
        if occurrence is None:
            decision = CorrectionDecision(
                correction_id=correction_id, applied=False, retransmission=False,
                target_occurrence=None, target_position=None,
                level=_norm_level(correction.level), amount=correction.amount,
                currency=correction.currency, findings=tuple(findings),
                effective_at=effective_at, sequence=sequence,
            )
            self._decisions.append(decision)
            return decision

        target_version, target_fin = self._baseline(occurrence, sequence)
        if target_fin is None:
            target_version, target_fin = self._all_occurrences()[occurrence]
        level = _norm_level(correction.level)
        if position_id is None and level == "SUBBAL":
            position_id = correction.position_id
        ok, mismatch = self._level_matches(correction, target_fin, position_id)
        if not ok:
            findings.append(mismatch)
            decision = CorrectionDecision(
                correction_id=correction_id, applied=False, retransmission=False,
                target_occurrence=occurrence, target_position=position_id,
                level=level, amount=correction.amount, currency=correction.currency,
                findings=tuple(findings), effective_at=effective_at, sequence=sequence,
            )
            self._decisions.append(decision)
            return decision

        old_value = _observed_value(target_fin, correction)
        if old_value is not None and correction.amount is not None:
            old_currency, old_amount, old_state = old_value
            if correction.currency and old_currency and correction.currency != old_currency:
                findings.append(Finding(
                    FindingCode.CURRENCY_MISMATCH.value,
                    "correction currency {} does not match original currency {}".format(
                        correction.currency, old_currency),
                ))
                decision = CorrectionDecision(
                    correction_id=correction_id, applied=False, retransmission=False,
                    target_occurrence=occurrence, target_position=position_id,
                    level=level, amount=correction.amount, currency=correction.currency,
                    findings=tuple(findings), effective_at=effective_at,
                    sequence=sequence,
                )
                self._decisions.append(decision)
                return decision
        decision = CorrectionDecision(
            correction_id=correction_id, applied=True, retransmission=False,
            target_occurrence=occurrence, target_position=position_id,
            level=level, amount=correction.amount, currency=correction.currency,
            findings=tuple(findings), effective_at=effective_at, sequence=sequence,
        )
        self._decisions.append(decision)
        self._corrections_by_id[correction_id] = (correction, decision)
        return decision

    apply = submit

    def _corrections_up_to(self, as_of_sequence=None):
        decisions = []
        seen = set()
        for correction, decision in self._corrections_by_id.values():
            if not decision.applied:
                continue
            if as_of_sequence is not None and decision.sequence > as_of_sequence:
                continue
            if decision.correction_id in seen:
                continue
            seen.add(decision.correction_id)
            decisions.append((correction, decision))
        decisions.sort(key=lambda pair: pair[1].sequence)
        return decisions

    def effective(self, as_of=None):
        occurrences = self._all_occurrences()
        corrections = self._corrections_up_to(as_of)
        by_occurrence = {}
        for correction, decision in corrections:
            by_occurrence.setdefault(decision.target_occurrence, []).append((correction, decision))
        result = []
        for key, (version, fin) in occurrences.items():
            total = fin.hold
            positions = {p.identifier or str(p.order): EffectivePosition(
                occurrence_id=key,
                position_id=p.identifier,
                currency=p.currency,
                amount=p.amount,
                state=p.state,
                line_range=p.line_range,
                original=p,
            ) for p in fin.positions.values()}
            applied_ids = []
            for correction, decision in by_occurrence.get(key, []):
                applied_ids.append(decision.correction_id)
                if decision.level == "FIN":
                    line_range = fin.hold.line_range if fin.hold else fin.line_range
                    total = correction.hold_value(line_range)
                elif decision.level == "SUBBAL":
                    pkey = decision.target_position or correction.position_id
                    original_position = positions.get(pkey)
                    positions[pkey] = EffectivePosition(
                        occurrence_id=key,
                        position_id=pkey,
                        currency=correction.currency,
                        amount=correction.amount,
                        state=ValueState.PRESENT if correction.amount is not None else ValueState.NO_VALUE,
                        line_range=original_position.line_range if original_position else fin.line_range,
                        original=original_position.original if original_position else None,
                        corrections=((original_position.corrections if original_position else ()) + (decision.correction_id,)),
                    )
            total_state = total.state if total else ValueState.ABSENT
            result.append(EffectiveFin(
                occurrence_id=key,
                external_id=fin.external_id,
                isin=fin.isin,
                product_code=fin.product_code,
                name=fin.name,
                total=total.amount if total and total.is_present else None,
                total_currency=total.currency if total else None,
                total_state=total_state,
                positions=tuple(positions.values()),
                corrections=tuple(applied_ids),
                original=fin,
            ))
        return EffectiveHoldings(tuple(result), tuple(d for _, d in corrections))

    def check_receipt(self, receipt, as_of_sequence=None, require_after=None):
        """Check an old returned table against holdings signed after a correction.

        ``require_after`` names a correction id: the receipt claims to be signed
        after that correction, so it must show the post-correction values and
        cannot simultaneously show the old values.
        """

        effective = self.effective(None if require_after else as_of_sequence)
        findings = []
        checks = 0
        required_decision = None
        if require_after is not None:
            required_decision = next(
                (d for d in self._decisions
                 if d.correction_id == str(require_after)), None)
            if required_decision is None or not required_decision.applied:
                findings.append(Finding(
                    FindingCode.NO_TARGET.value,
                    "receipt {} claims to follow correction {}, but that "
                    "correction was not applied".format(
                        receipt.receipt_id, require_after),
                ))
        if receipt.superseded_after:
            findings.append(Finding(
                FindingCode.RECEIPT_CONFLICT.value,
                "receipt {} predates correction {} and cannot also be signed "
                "after it".format(receipt.receipt_id, receipt.superseded_after),
            ))
        for item in receipt.values:
            if isinstance(item, (tuple, list)) and len(item) >= 3:
                occurrence_ref, position_ref, expected = item[0], item[1], item[2]
            elif isinstance(item, (tuple, list)) and len(item) == 2:
                occurrence_ref, position_ref, expected = item[0], None, item[1]
            else:
                continue
            checks += 1
            occurrence_ref = str(occurrence_ref)
            fin = effective.fin(occurrence_ref)
            if fin is None:
                findings.append(Finding(
                    FindingCode.NO_TARGET.value,
                    "receipt {} references unknown occurrence {}".format(
                        receipt.receipt_id, occurrence_ref),
                ))
                continue
            expected_amount = _coerce_amount(expected)
            if position_ref is not None:
                position = fin.position(str(position_ref))
                if position is None:
                    findings.append(Finding(
                        FindingCode.NO_TARGET.value,
                        "receipt {} references unknown position {}:{}".format(
                            receipt.receipt_id, occurrence_ref, position_ref),
                    ))
                    continue
                actual = position.amount
                if actual != expected_amount:
                    findings.append(Finding(
                        FindingCode.RECEIPT_CONFLICT.value,
                        "receipt {} says {}:{}={}, effective value is {}".format(
                            receipt.receipt_id, occurrence_ref, position_ref,
                            expected_amount, actual),
                    ))
            else:
                actual = fin.total
                if actual != expected_amount or (
                        expected_amount is not None and fin.total_state is not ValueState.PRESENT):
                    findings.append(Finding(
                        FindingCode.RECEIPT_CONFLICT.value,
                        "receipt {} says {}.total={}, effective value is {}".format(
                            receipt.receipt_id, occurrence_ref, expected_amount, actual),
                    ))
        # Receipts can also be a mapping of "<occurrence>:<position>" to value.
        if isinstance(receipt.values, Mapping):
            for key, expected in receipt.values.items():
                occurrence_ref, position_ref = _split_ref(key)
                fin = effective.fin(occurrence_ref)
                if fin is None:
                    findings.append(Finding(
                        FindingCode.NO_TARGET.value,
                        "receipt {} references unknown occurrence {}".format(
                            receipt.receipt_id, occurrence_ref),
                    ))
                    continue
                expected_amount = _coerce_amount(expected)
                if position_ref and fin.position(position_ref) is None:
                    findings.append(Finding(
                        FindingCode.NO_TARGET.value,
                        "receipt {} references unknown position {}:{}".format(
                            receipt.receipt_id, occurrence_ref, position_ref),
                    ))
                    continue
                actual = (fin.position(position_ref).amount if position_ref else fin.total)
                if actual != expected_amount:
                    findings.append(Finding(
                        FindingCode.RECEIPT_CONFLICT.value,
                        "receipt {} says {}={}, effective value is {}".format(
                            receipt.receipt_id, key, expected_amount, actual),
                    ))
        if not checks and not isinstance(receipt.values, Mapping):
            findings.append(Finding(
                FindingCode.NO_TARGET.value,
                "receipt {} has no values".format(receipt.receipt_id),
            ))
        check = ReceiptCheck(receipt_id=receipt.receipt_id, ok=not findings,
                             findings=tuple(findings))
        self._receipt_checks.append(check)
        return check

    def conflicts(self):
        """Return findings that indicate a contradiction between signed evidence."""

        findings = [
            finding for finding in self._findings
            if finding.code in (
                FindingCode.AMBIGUOUS_CORRECTION.value,
                FindingCode.DUPLICATE_CORRECTION_CONFLICT.value,
                FindingCode.EVIDENCE_CONFLICT.value,
                FindingCode.CURRENCY_MISMATCH.value,
                FindingCode.LEVEL_MISMATCH.value,
                FindingCode.PRODUCT_MISMATCH.value,
            )
        ]
        for version in self._versions:
            for correction, decision in self._corrections_up_to():
                if version.sequence <= decision.sequence:
                    continue
                if not decision.applied:
                    continue
                fin = version.fin(decision.target_occurrence)
                if fin is None:
                    continue
                value = _observed_value(fin, decision)
                if value is None:
                    continue
                observed_currency, observed_amount, observed_state = value
                if observed_amount != decision.amount:
                    findings.append(Finding(
                        FindingCode.EVIDENCE_CONFLICT.value,
                        "signed version {} shows {}={} after correction {}, but "
                        "effective value is {}".format(
                            version.version_id,
                            decision.target,
                            observed_amount,
                            decision.correction_id,
                            decision.amount),
                        fin.line_range,
                        fin.line_range,
                    ))
        return tuple(findings)

    def report(self, version_id=None):
        """Return a machine-readable report for offline review."""

        findings = list(self.conflicts())
        payload = {
            "versions": [
                {
                    "version_id": v.version_id,
                    "label": v.label,
                    "signed_at": v.signed_at.isoformat(),
                    "fin_count": len(v.fins),
                } for v in self._versions
            ],
            "corrections": [d.to_dict() for d in self._decisions],
            "effective": self.effective().to_dict(),
            "receipts": [c.to_dict() for c in self._receipt_checks],
            "findings": [f.to_dict() for f in findings],
        }
        if version_id is not None:
            payload["reopened"] = self.reopen(version_id).to_dict()
        return payload

    def pending_states(self):
        """List review states: unclosed fragments and clauses with no value."""

        states = []
        scopes = [(v.version_id, fragment) for v in self._versions
                  for fragment in v.fragments]
        scopes.extend(("pending", fragment) for fragment in self._pending_fragments)
        for version_id, fragment in scopes:
            if not fragment.closed and not any(
                    f.code == FindingCode.UNCLOSED_FRAGMENT.value
                    for f in fragment.findings):
                states.append({
                    "version_id": version_id,
                    "code": FindingCode.UNCLOSED_FRAGMENT.value,
                    "line_range": fragment.line_range.to_dict(),
                })
            for finding in fragment.findings:
                if finding.code in (
                        FindingCode.UNCLOSED_FRAGMENT.value,
                        FindingCode.UNCLOSED_FIN.value,
                        FindingCode.UNCLOSED_SUBBAL.value,
                        FindingCode.NO_VALUE.value):
                    states.append({
                        "version_id": version_id,
                        "code": finding.code,
                        "line_range": finding.line_range.to_dict() if finding.line_range else None,
                    })
        return tuple(states)


MT535Reconciler = HoldingsReconciler
SignedHoldings = HoldingsReconciler


def _fin_signature(fin):
    return (
        fin.isin,
        fin.product_code,
        fin.hold.raw if fin.hold else None,
        fin.hold.amount if fin.hold else None,
        tuple((p.identifier, p.hold.raw if p.hold else None,
               p.hold.amount if p.hold else None, p.line_range) for p in fin.positions),
    )


def _correction_signature(correction):
    return (
        _norm_level(correction.level),
        correction.currency,
        correction.amount,
        correction.raw_amount,
        correction.isin,
        correction.product_code,
        correction.position_id,
        str(correction.target) if correction.target else None,
        tuple(str(e) for e in correction.evidence),
        tuple(str(c) for c in correction.candidates),
        _norm_level(correction.approved_level),
        correction.confirmed,
    )


def _observed_value(data, correction):
    """Return the observed (currency, amount, state) for the correction level.

    ``data`` may be a raw Fin or a merged observation. Both have a ``hold`` and
    ``positions`` (position lookup) shape.
    """

    level = _norm_level(correction.level)
    if level == "FIN":
        hold = data.hold
        if hold is None:
            return None
        return hold.currency, hold.amount, hold.state
    if level == "SUBBAL":
        position = data.position(correction.position_id) if correction.position_id else None
        if position is None or position.hold is None:
            return None
        return position.currency, position.amount, position.state
    return None


def _merge_observations(observations):
    """Merge FIN snapshots field-by-field.

    An individual SUBBAL reissue normally contains no FIN-level HOLD. Its
    absence must not clear a total that was reported by the original FIN. Any
    later explicit value (including a reported zero) replaces the older one.
    """

    merged = None
    for observation in observations:
        if merged is None:
            merged = _copy_state(observation)
            continue
        if observation.hold is not None:
            merged["hold"] = observation.hold
        for position in observation.positions:
            key = _position_key(position)
            existing = merged["positions"].get(key)
            if position.hold is not None or existing is None:
                merged["positions"][key] = position
        for attr in ("isin", "product_code", "name"):
            value = getattr(observation, attr)
            if value:
                merged[attr] = value
    return _MergedObservation(**merged)


class _MergedObservation:
    def __init__(self, isin=None, product_code=None, name=None, hold=None,
                 positions=None, occurrence_id=None, external_id=None,
                 source=None, line_range=None):
        self.isin = isin
        self.product_code = product_code
        self.name = name
        self.hold = hold
        self.positions = positions or {}
        self.occurrence_id = occurrence_id
        self.external_id = external_id
        self.source = source
        self.line_range = line_range

    def position(self, identifier):
        if identifier is None:
            return None
        for key, position in self.positions.items():
            if key == identifier or (position.identifier == identifier):
                return position
        return None

    def position_amount(self, identifier):
        position = self.position(identifier)
        return position.amount if position else None

    def position_currency(self, identifier):
        position = self.position(identifier)
        return position.currency if position else None

    @property
    def total(self):
        return self.hold.amount if self.hold and self.hold.is_present else None

    @property
    def total_currency(self):
        return self.hold.currency if self.hold else None

    @property
    def total_state(self):
        return self.hold.state if self.hold else ValueState.ABSENT


def _copy_state(observation):
    return {
        "isin": observation.isin,
        "product_code": observation.product_code,
        "name": observation.name,
        "hold": observation.hold,
        "positions": {_position_key(position): position
                      for position in observation.positions},
        "occurrence_id": observation.occurrence_id,
        "external_id": observation.external_id,
        "source": observation.source,
        "line_range": observation.line_range,
    }


def _position_key(position):
    return position.identifier or str(position.order)


def reconcile_fragments(fragment_texts, corrections=(), version_ids=None,
                        signed_at=None):
    """Convenience wrapper for a small offline archive."""

    reconciler = HoldingsReconciler()
    for index, text in enumerate(fragment_texts):
        version_id = version_ids[index] if version_ids else "v{}".format(index + 1)
        reconciler.sign(text, version_id=version_id,
                        signed_at=signed_at[index] if isinstance(signed_at, (list, tuple))
                        else signed_at)
    for correction in corrections:
        reconciler.submit(correction)
    return reconciler
