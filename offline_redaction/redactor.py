"""Offline redaction of STOMP frame headers before publishing header copies.

The module is deliberately separate from the normal stomp.py read path
(:func:`stomp.utils.parse_frame` and friends stay untouched).  It works on the
physical header lines of a captured frame so that positions can be preserved
even though stomp.py's parsed header dictionary collapses repeated headers and
STOMP 1.2 escape-unescaped keys.

Two reader views are supported on the published copy:

* :func:`new_reader` -- the stomp.py parsed dictionary (first physical value
  wins for any logical key, per ``parse_headers``).
* :func:`old_reader` -- an Nth-occurrence lookup on the raw, on-wire header
  spelling, which keeps working for legacy endpoints that address a specific
  physical literal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from stomp.utils import HEADER_LINE_RE, LINE_END_RE, PREAMBLE_END_RE, decode, encode

# Check tickets tracked by the support/approval workflow.
TICKET_NEW_READER_FIRST = "CHK-NEW-01"        # parsed dict, first value wins
TICKET_OLD_THIRD_POSITION = "CHK-OLD-01"      # 3rd raw occurrence must survive in place
TICKET_SECOND_DELETE_ONLY = "CHK-DEL-01"      # 2nd x-client may only be deleted
TICKET_COLLISION_FIRST_WINS = "CHK-KEY-01"    # unescaped key collision, first wins
TICKET_PUBLIC_SCOPE = "CHK-PUB-01"            # no hidden value anywhere in the copy

# Per-physical-header actions allowed by an approval sheet.
KEEP = "keep"
REPLACE = "replace"
DELETE = "delete"
PLACEHOLDER = "placeholder"

# Reason codes emitted on the receipt. The receipt never carries header keys or
# values, only the original frame line number and one of these codes.
REASON = {
    KEEP: "RETAINED",
    REPLACE: "REDACTED_APPROVED_REPLACEMENT",
    DELETE: "DELETED",
    PLACEHOLDER: "REDACTED_POSITION_PLACEHOLDER",
}

# STOMP 1.2 header escape map (mirrors stomp.utils._HEADER_ESCAPES so that a
# forbidden string re-encoded for the wire is still recognised as forbidden).
_FORWARD_ESCAPES = {
    "\\": "\\\\",
    "\r": "\\r",
    "\n": "\\n",
    ":": "\\c",
}
_UNESCAPE_RE = re.compile(r"\\.")
_HEADER_UNESCAPES = {
    "\\r": "\r",
    "\\n": "\n",
    "\\c": ":",
    "\\\\": "\\",
}


def unescape_header(text):
    """STOMP 1.2 header unescape, matching stomp.utils.parse_headers semantics."""

    def _sub(match):
        escaped = match.group(0)
        return _HEADER_UNESCAPES.get(escaped, escaped)

    return _UNESCAPE_RE.sub(_sub, text)


def _escape_for_wire(text):
    return "".join(_FORWARD_ESCAPES.get(ch, ch) for ch in text)


@dataclass(frozen=True)
class PhysicalHeader:
    """One physical header line, addressed by frame line number and ordinal."""

    ordinal: int
    line_no: int
    raw_key: str
    raw_value: str

    @property
    def logical_key(self):
        return unescape_header(self.raw_key)


@dataclass(frozen=True)
class ReceiptLine:
    line_no: int
    reason: str


@dataclass(frozen=True)
class HeaderRule:
    """An approval entry for one physical header ordinal.

    ``approved_value`` is required for :data:`REPLACE` and :data:`PLACEHOLDER`
    and must be the exact, pre-approved public text. Rules may only address
    ordinals that exist in the frame; there is no action that inserts a new
    physical slot.
    """

    ordinal: int
    action: str
    approved_value: str | None = None
    reason: str = ""


@dataclass
class RedactionResult:
    ok: bool
    published: bytes | None = None
    receipt: list[ReceiptLine] = field(default_factory=list)
    edits: int = 0
    violations: list[str] = field(default_factory=list)
    conflicting_tickets: list[str] = field(default_factory=list)


def split_physical_headers(raw_frame):
    """Return the command, physical header lines and raw body of a frame."""
    mat = PREAMBLE_END_RE.search(raw_frame)
    if mat:
        preamble_end, body_start = mat.start(), mat.end()
    else:
        preamble_end, body_start = len(raw_frame), len(raw_frame)

    preamble = decode(raw_frame[0:preamble_end])
    preamble_lines = LINE_END_RE.split(preamble)
    body = raw_frame[body_start:]

    first = 0
    while first < len(preamble_lines) and preamble_lines[first] == "":
        first += 1
    if first >= len(preamble_lines):
        return "", [], body

    command = preamble_lines[first]
    headers = []
    ordinal = 0
    for idx in range(first + 1, len(preamble_lines)):
        line = preamble_lines[idx]
        if line == "":
            break
        match = HEADER_LINE_RE.match(line)
        if not match:
            continue
        headers.append(PhysicalHeader(
            ordinal=ordinal,
            line_no=idx + 1,
            raw_key=match.group("key"),
            raw_value=match.group("value"),
        ))
        ordinal += 1
    return command, headers, body


def _audit_scope(published, forbidden_values):
    """Fail if any hidden value appears literally or re-escaped anywhere."""
    text = decode(published)
    violations = []
    for secret in forbidden_values:
        candidates = {secret, _escape_for_wire(secret)}
        for candidate in candidates:
            if candidate and candidate in text:
                violations.append(
                    "%s: forbidden value present (or escape-encoded) in published copy"
                    % TICKET_PUBLIC_SCOPE
                )
                break
    return violations


def redact_frame(raw_frame, rules, *, allow_placeholder, forbidden_values):
    """Produce the publishable copy, or reject the frame with ticket names.

    :param bytes raw_frame: the captured offline STOMP frame.
    :param list[HeaderRule] rules: approval entries keyed by physical ordinal.
    :param bool allow_placeholder: whether the approval sheet permits an
        explicit, non-sensitive placeholder to hold an original physical slot.
    :param list[str] forbidden_values: every approved-hidden original value;
        none of these may appear in the published copy in any escape form.
    """
    command, headers, body = split_physical_headers(raw_frame)
    if not headers:
        return RedactionResult(ok=False, violations=["frame has no headers"])

    by_ordinal = {rule.ordinal: rule for rule in rules}
    if any(rule.ordinal < 0 or rule.ordinal >= len(headers) for rule in rules):
        return RedactionResult(
            ok=False,
            violations=["rules may only address original physical positions; no insertion allowed"],
        )

    xclient = [h.ordinal for h in headers if h.raw_key == "x-client"]
    if len(xclient) < 3:
        return RedactionResult(ok=False, violations=["expected three x-client occurrences"])

    first, second, third = xclient[0], xclient[1], xclient[2]
    first_rule = by_ordinal.get(first)
    if first_rule is None or first_rule.action != REPLACE:
        return RedactionResult(
            ok=False,
            violations=["%s: first x-client must use the approved replacement" % TICKET_NEW_READER_FIRST],
        )
    third_rule = by_ordinal.get(third)
    if third_rule is not None and third_rule.action != KEEP:
        return RedactionResult(
            ok=False,
            violations=["%s: third x-client (registered legacy value) must be retained" % TICKET_OLD_THIRD_POSITION],
        )

    second_rule = by_ordinal.get(second)
    if second_rule is None or second_rule.action == KEEP:
        return RedactionResult(
            ok=False,
            violations=["%s: second x-client is delete-only and has no approved delete/hold rule" % TICKET_SECOND_DELETE_ONLY],
        )
    second_action = second_rule.action
    if second_action not in (DELETE, PLACEHOLDER):
        return RedactionResult(
            ok=False,
            violations=["%s: second x-client may only be deleted or position-held" % TICKET_SECOND_DELETE_ONLY],
        )
    if second_action == PLACEHOLDER and not allow_placeholder:
        return RedactionResult(
            ok=False,
            violations=["approval sheet does not authorise a position-holding placeholder"],
        )

    # A hard delete of the second occurrence shifts the registered third
    # occurrence to the second slot: the delete-only ticket and the
    # keep-old-position ticket cannot both be honoured without a placeholder.
    if second_action == DELETE:
        return RedactionResult(
            ok=False,
            conflicting_tickets=[TICKET_SECOND_DELETE_ONLY, TICKET_OLD_THIRD_POSITION],
            violations=[
                "hard delete shifts the third x-client occurrence; no placeholder authorised to hold the slot",
            ],
        )

    receipt = []
    published_lines = [command]
    edits = 0
    for header in headers:
        rule = by_ordinal.get(header.ordinal)
        action = rule.action if rule else KEEP
        if action in (REPLACE, PLACEHOLDER):
            if not rule.approved_value:
                return RedactionResult(ok=False, violations=["missing approved public value at line %d" % header.line_no])
            if rule.approved_value in forbidden_values:
                return RedactionResult(
                    ok=False,
                    violations=["%s: approved text at line %d is itself a hidden value" % (TICKET_PUBLIC_SCOPE, header.line_no)],
                )
            published_lines.append("%s:%s" % (header.raw_key, rule.approved_value))
            edits += 1
        elif action == DELETE:
            edits += 1
        else:
            published_lines.append("%s:%s" % (header.raw_key, header.raw_value))
        receipt.append(ReceiptLine(line_no=header.line_no, reason=REASON[action]))

    published = encode("\n".join(published_lines) + "\n\n") + body
    violations = _audit_scope(published, forbidden_values)
    if violations:
        return RedactionResult(ok=False, violations=violations, receipt=receipt)

    return RedactionResult(
        ok=True,
        published=published,
        receipt=receipt,
        edits=edits,
    )


def new_reader(published_frame):
    """The new troubleshooting program: stomp.py parsed header dictionary."""
    from stomp.utils import parse_frame

    return parse_frame(published_frame).headers


def old_reader(published_frame, literal_key, occurrence):
    """The legacy troubleshooting program: Nth raw occurrence of a literal key."""
    _, headers, _ = split_physical_headers(published_frame)
    seen = 0
    for header in headers:
        if header.raw_key == literal_key:
            seen += 1
            if seen == occurrence:
                return header.raw_value
    return None
