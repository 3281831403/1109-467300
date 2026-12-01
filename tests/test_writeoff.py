# -----------------------------------------------------------------------------
# test_writeoff.py
#
# Behavioral tests for the write-off feed under immediate (legacy) and pending
# (optional) semantic actions.  Run directly or under pytest:
#
#     python test_writeoff.py
#     pytest test_writeoff.py
# -----------------------------------------------------------------------------
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from writeoff_feed import EOF_INPUT, MAIN_INPUT
from writeoff_ledger import ImmediateLedger, PendingLedger
from writeoff_parser import (build_immediate_parser, build_pending_parser,
                             parse_feed)


def fees_for(ledger, record):
    return [fee for fee in ledger.fees if fee[3] == record]


class ImmediateSemanticsTests(unittest.TestCase):
    def test_main_feed_keeps_dangling_fees(self):
        ledger = ImmediateLedger()
        parser, lexer = build_immediate_parser(ledger)
        parse_feed(parser, lexer, ledger, MAIN_INPUT)

        accepted = [record for record, _request, _details in ledger.records]
        self.assertEqual(accepted, ['R1', 'R3', 'R4'])

        # Record A (R2) was rejected, but its pre-registered fees survive and
        # already consumed archive numbers.
        rejected = [record for record, _reason, _dropped in ledger.rejections]
        self.assertIn('R2', rejected)
        self.assertEqual([fee[2] for fee in fees_for(ledger, 'R2')],
                         ['D1', 'D2'])

        # The next record B, reusing request REQA, gets yet another fee: the
        # legacy interface cannot tell the pre-registered fees apart.
        request_fees = [fee for fee in ledger.fees if fee[1] == 'REQA']
        self.assertEqual([(fee[2], fee[3]) for fee in request_fees],
                         [('D1', 'R2'), ('D2', 'R2'), ('D1', 'R3')])
        self.assertEqual(ledger.next_archive_no, 6)

    def test_truncated_feed_leaves_one_dangling_fee(self):
        ledger = ImmediateLedger()
        parser, lexer = build_immediate_parser(ledger)
        parse_feed(parser, lexer, ledger, EOF_INPUT)

        self.assertEqual(ledger.records, [])
        self.assertEqual(len(ledger.fees), 1)
        self.assertEqual(ledger.fees[0][:3], (1, 'REQE', 'D4'))
        self.assertEqual(ledger.rejections[0][1], 'truncated at EOF')


class PendingSemanticsTests(unittest.TestCase):
    def test_broken_record_is_voided_without_archive_number(self):
        ledger = PendingLedger()
        parser, lexer = build_pending_parser(ledger)
        parse_feed(parser, lexer, ledger, MAIN_INPUT)

        # Unrelated good records before and after still land normally.
        accepted = [(record, details)
                    for record, _request, details in ledger.records]
        self.assertEqual(accepted,
                         [('R1', ('D9',)),
                          ('R3', ('D1',)),
                          ('R4', ('D7',))])

        # Record A (R2) is fully rolled back: no committed fee, no archive
        # number occupied, and the rolled-back details are on the audit line.
        self.assertEqual(fees_for(ledger, 'R2'), [])
        rejection = ledger.rejections[0]
        self.assertEqual(rejection[0], 'R2')
        self.assertEqual(rejection[2], ('D1', 'D2'))

        # Record B reuses A's request number but is the only REQA fee booked.
        request_fees = [fee for fee in ledger.fees if fee[1] == 'REQA']
        self.assertEqual(len(request_fees), 1)
        self.assertEqual((request_fees[0][2], request_fees[0][3]),
                         ('D1', 'R3'))

        # Archive numbers stay contiguous: the voided record skipped nothing.
        self.assertEqual([fee[0] for fee in ledger.fees], [1, 2, 3])
        self.assertEqual(ledger.next_archive_no, 4)
        self.assertEqual(ledger.open_pending(), ())

    def test_group_correction_keeps_record_alive(self):
        ledger = PendingLedger()
        parser, lexer = build_pending_parser(
            ledger, group_correction=True)
        parse_feed(parser, lexer, ledger, MAIN_INPUT)

        # With the internal correction rule, record A closes legally and both
        # of its details are delivered.
        self.assertEqual(fees_for(ledger, 'R2'),
                         [(2, 'REQA', 'D1', 'R2'),
                          (3, 'REQA', 'D2', 'R2')])
        self.assertEqual(ledger.rejections, [])
        self.assertEqual(ledger.corrections, [('R2', 'D2', 'X')])
        accepted = [record for record, _request, _details in ledger.records]
        self.assertEqual(accepted, ['R1', 'R2', 'R3', 'R4'])
        self.assertEqual(ledger.open_pending(), ())

    def test_truncated_feed_commits_nothing(self):
        ledger = PendingLedger()
        parser, lexer = build_pending_parser(ledger)
        parse_feed(parser, lexer, ledger, EOF_INPUT)

        self.assertEqual(ledger.records, [])
        self.assertEqual(ledger.fees, [])
        self.assertEqual(ledger.next_archive_no, 1)
        self.assertEqual(ledger.rejections,
                         [('R1', 'truncated at EOF', ('D4',))])
        self.assertEqual(ledger.open_pending(), ())


if __name__ == '__main__':
    unittest.main()
