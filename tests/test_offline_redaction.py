import pytest

from stomp.utils import parse_frame
from offline_redaction import (
    DELETE,
    KEEP,
    PLACEHOLDER,
    REPLACE,
    TICKET_NEW_READER_FIRST,
    TICKET_OLD_THIRD_POSITION,
    TICKET_PUBLIC_SCOPE,
    TICKET_SECOND_DELETE_ONLY,
    HeaderRule,
    new_reader,
    old_reader,
    redact_frame,
)

# Synthetic offline frame. No real secrets: every value is a local test string.
# Physical layout (line 1 is the command):
#   line 2: x-client:SECRET-ALPHA        (1st occurrence -> approved replacement)
#   line 3: x-client:SECRET-BETA         (2nd occurrence -> delete-only slot)
#   line 4: x-client:legacy-registered   (3rd occurrence -> registered legacy value)
#   line 5: x-cl\ient:collision-first    (physical literal A)
#   line 6: x-cl\\ient:collision-second  (physical literal B; A and B unescape
#                                         to the same stomp.py dictionary key)
#   line 7: token:a\b                    (hidden value containing a backslash)
FRAME = (
    b"MESSAGE\n"
    b"x-client:SECRET-ALPHA\n"
    b"x-client:SECRET-BETA\n"
    b"x-client:legacy-registered\n"
    + r"x-cl\ient:collision-first".encode() + b"\n"
    + r"x-cl\\ient:collision-second".encode() + b"\n"
    + r"token:a\b".encode() + b"\n"
    + b"\nbody\x00"
)

FORBIDDEN = ["SECRET-ALPHA", "SECRET-BETA", r"a\b"]

APPROVED_RULES = [
    HeaderRule(ordinal=0, action=REPLACE, approved_value="endpoint-new"),
    HeaderRule(ordinal=1, action=PLACEHOLDER, approved_value="REDACTED"),
    HeaderRule(ordinal=2, action=KEEP),
    HeaderRule(ordinal=5, action=REPLACE, approved_value="token-public"),
]


def test_minimal_edit_copy_satisfies_both_readers():
    result = redact_frame(FRAME, APPROVED_RULES, allow_placeholder=True, forbidden_values=FORBIDDEN)

    assert result.ok
    # Two physical headers changed: the first x-client replacement and the
    # position-holding second x-client; plus the token replacement = 3 edits.
    assert result.edits == 3

    published = result.published
    parsed = new_reader(published)

    # New reader: parsed dictionary, first x-client value wins and is the
    # approved first-line replacement.
    assert parsed["x-client"] == "endpoint-new"

    # Old reader: registered value is still the 3rd raw occurrence in place.
    assert old_reader(published, "x-client", 3) == "legacy-registered"
    # The held slot is exactly the 2nd occurrence.
    assert old_reader(published, "x-client", 2) == "REDACTED"
    assert old_reader(published, "x-client", 1) == "endpoint-new"


def test_unescaped_key_collision_first_wins_for_new_reader():
    result = redact_frame(FRAME, APPROVED_RULES, allow_placeholder=True, forbidden_values=FORBIDDEN)
    published = result.published
    parsed = new_reader(published)

    # Both physical literals unescape to logical key x-cl\ient: first wins.
    assert parsed["x-cl\\ient"] == "collision-first"
    # Old reader still addresses the specific second physical literal.
    assert old_reader(published, "x-cl\\\\ient", 1) == "collision-second"


def test_published_copy_contains_no_hidden_value_in_any_escape_form():
    result = redact_frame(FRAME, APPROVED_RULES, allow_placeholder=True, forbidden_values=FORBIDDEN)
    text = result.published.decode()

    for secret in FORBIDDEN:
        assert secret not in text
    # The backslash-bearing secret, if re-escaped for the wire, must be absent too.
    assert r"a\\b" not in text
    assert TICKET_PUBLIC_SCOPE not in text


def test_receipt_shows_only_original_line_numbers_and_reasons():
    result = redact_frame(FRAME, APPROVED_RULES, allow_placeholder=True, forbidden_values=FORBIDDEN)
    rendered = repr([(entry.line_no, entry.reason) for entry in result.receipt])

    assert "(2, 'REDACTED_APPROVED_REPLACEMENT')" in rendered
    assert "(3, 'REDACTED_POSITION_PLACEHOLDER')" in rendered
    assert "(4, 'RETAINED')" in rendered
    for secret in FORBIDDEN:
        assert secret not in rendered


def test_hard_delete_without_placeholder_rejects_frame_and_names_tickets():
    delete_rules = [
        HeaderRule(ordinal=0, action=REPLACE, approved_value="endpoint-new"),
        HeaderRule(ordinal=1, action=DELETE),
        HeaderRule(ordinal=5, action=REPLACE, approved_value="token-public"),
    ]
    result = redact_frame(FRAME, delete_rules, allow_placeholder=False, forbidden_values=FORBIDDEN)

    assert not result.ok
    assert set(result.conflicting_tickets) == {
        TICKET_SECOND_DELETE_ONLY,
        TICKET_OLD_THIRD_POSITION,
    }
    assert result.published is None


def test_placeholder_disallowed_rejects_even_when_rule_requests_one():
    result = redact_frame(FRAME, APPROVED_RULES, allow_placeholder=False, forbidden_values=FORBIDDEN)

    assert not result.ok
    assert result.published is None
    assert result.conflicting_tickets == []
    assert any("placeholder" in msg for msg in result.violations)


def test_insertion_beyond_original_positions_is_rejected():
    rules = APPROVED_RULES + [HeaderRule(ordinal=9, action=PLACEHOLDER, approved_value="REDACTED")]
    result = redact_frame(FRAME, rules, allow_placeholder=True, forbidden_values=FORBIDDEN)

    assert not result.ok
    assert any("no insertion" in msg for msg in result.violations)


def test_escape_encoded_forbidden_value_is_caught():
    # A structurally valid frame whose kept header carries the escape-encoded
    # form of a forbidden value; the literal text never appears, so only the
    # re-escape audit can catch it.
    frame = (
        b"MESSAGE\n"
        b"x-client:SECRET-ALPHA\n"
        b"x-client:SECRET-BETA\n"
        b"x-client:legacy-registered\n"
        b"x-secret:a\\cb\n"
        b"\nbody\x00"
    )
    rules = [
        HeaderRule(ordinal=0, action=REPLACE, approved_value="endpoint-new"),
        HeaderRule(ordinal=1, action=PLACEHOLDER, approved_value="REDACTED"),
        HeaderRule(ordinal=3, action=KEEP),
    ]
    result = redact_frame(
        frame,
        rules,
        allow_placeholder=True,
        forbidden_values=["SECRET-ALPHA", "SECRET-BETA", "a:b"],
    )

    assert not result.ok
    assert any(TICKET_PUBLIC_SCOPE in msg for msg in result.violations)


def test_normal_read_path_frame_still_parses_unchanged():
    # The ordinary stomp.py read interface is untouched and still parses frames.
    frame = parse_frame(b"RECEIPT\nreceipt-id:message-12345\n\n")
    assert frame.headers == {"receipt-id": "message-12345"}
