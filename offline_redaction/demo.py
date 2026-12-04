"""End-to-end demonstration of the offline header-copy redaction workflow.

Run with:  .venv/bin/python -m offline_redaction.demo
All data below is synthetic; there are no real secrets in this file.
"""

from offline_redaction import (
    DELETE,
    KEEP,
    PLACEHOLDER,
    REPLACE,
    HeaderRule,
    new_reader,
    old_reader,
    redact_frame,
)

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

# Minimal-edit plan, keyed by physical ordinal:
#   0 x-client #1 -> approved replacement (new reader's official value)
#   1 x-client #2 -> explicit non-sensitive placeholder holding the slot
#   2 x-client #3 -> keep the registered legacy value, still 3rd occurrence
#   5 token       -> approved replacement
RULES = [
    HeaderRule(ordinal=0, action=REPLACE, approved_value="endpoint-new"),
    HeaderRule(ordinal=1, action=PLACEHOLDER, approved_value="REDACTED"),
    HeaderRule(ordinal=2, action=KEEP),
    HeaderRule(ordinal=5, action=REPLACE, approved_value="token-public"),
]


def show(title, text):
    print("=" * 72)
    print(title)
    print("-" * 72)
    print(text.decode() if isinstance(text, bytes) else text)


def main():
    show("ORIGINAL CAPTURED FRAME (physical lines)", FRAME)

    result = redact_frame(FRAME, RULES, allow_placeholder=True, forbidden_values=FORBIDDEN)
    assert result.ok, result.violations
    show("PUBLISHED HEADER COPY (%d physical edits)" % result.edits, result.published)

    parsed = new_reader(result.published)
    show(
        "NEW READER (stomp.py parsed dict; first value / first unescaped key wins)",
        "x-client            -> %s\nx-cl\\ient (collision) -> %s"
        % (parsed["x-client"], parsed["x-cl\\ient"]),
    )

    show(
        "OLD READER (Nth raw occurrence by literal spelling)",
        "x-client 3rd -> %s\nx-client 2nd -> %s (slot held, position unchanged)\n"
        "x-cl\\\\ient 1st -> %s (specific original literal)"
        % (
            old_reader(result.published, "x-client", 3),
            old_reader(result.published, "x-client", 2),
            old_reader(result.published, "x-cl\\\\ient", 1),
        ),
    )

    show(
        "RECEIPT (original line number + reason only)",
        "\n".join("line %d: %s" % (r.line_no, r.reason) for r in result.receipt),
    )

    delete_rules = [
        HeaderRule(ordinal=0, action=REPLACE, approved_value="endpoint-new"),
        HeaderRule(ordinal=1, action=DELETE),
        HeaderRule(ordinal=5, action=REPLACE, approved_value="token-public"),
    ]
    rejected = redact_frame(FRAME, delete_rules, allow_placeholder=False, forbidden_values=FORBIDDEN)
    show(
        "REJECTED PLAN (hard delete, no placeholder): frame returned, no copy published",
        "conflicting tickets: %s\nreasons: %s"
        % (", ".join(rejected.conflicting_tickets), "; ".join(rejected.violations)),
    )


if __name__ == "__main__":
    main()
