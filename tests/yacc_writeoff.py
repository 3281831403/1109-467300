# -----------------------------------------------------------------------------
# yacc_writeoff.py
#
# End-to-end demonstration of the write-off feed under the legacy immediate
# semantics and the optional pending semantics.  Run directly:
#
#     python yacc_writeoff.py
#
# Scenario MAIN_INPUT:
#   R1 -- unrelated good record before the broken one,
#   R2 (record A) -- detail 1 enters its semantic action, detail 2 hits a bad
#     token inside its semicolon group; recovery skips through the semicolon
#     and record A's own END marker is still reached,
#   R3 (record B) -- same day, reusing record A's request number REQA,
#   R4 -- unrelated good record after B.
#
# Scenario EOF_INPUT ends inside a broken record: no END marker exists and
# none must be fabricated.
# -----------------------------------------------------------------------------
from writeoff_feed import EOF_INPUT, MAIN_INPUT
from writeoff_ledger import ImmediateLedger, PendingLedger
from writeoff_parser import build_immediate_parser, build_pending_parser, parse_feed


def run_immediate():
    print("=== immediate semantics, main feed ===")
    ledger = ImmediateLedger()
    parser, lexer = build_immediate_parser(ledger)
    parse_feed(parser, lexer, ledger, MAIN_INPUT)
    ledger.audit_report()

    print("=== immediate semantics, truncated feed ===")
    ledger = ImmediateLedger()
    parser, lexer = build_immediate_parser(ledger)
    parse_feed(parser, lexer, ledger, EOF_INPUT)
    ledger.audit_report()


def run_pending():
    print("=== pending semantics, main feed ===")
    ledger = PendingLedger()
    parser, lexer = build_pending_parser(ledger)
    parse_feed(parser, lexer, ledger, MAIN_INPUT)
    ledger.audit_report()

    print("=== pending semantics with group correction, main feed ===")
    ledger = PendingLedger()
    parser, lexer = build_pending_parser(ledger, group_correction=True)
    parse_feed(parser, lexer, ledger, MAIN_INPUT)
    ledger.audit_report()

    print("=== pending semantics, truncated feed ===")
    ledger = PendingLedger()
    parser, lexer = build_pending_parser(ledger)
    parse_feed(parser, lexer, ledger, EOF_INPUT)
    ledger.audit_report()


if __name__ == '__main__':
    run_immediate()
    run_pending()
