import os.path
from unittest import TestCase
from pyxlsb2 import open_workbook
from pyxlsb2.approval import ApprovalLedger

XLSB = os.path.join('test_files', 'rich.xlsb')
TEXT = 'A\U0002000BB'
KEPT = 'A\U0002000B'


class ApprovalWorkflowTestCase(TestCase):
    def _cells(self, workbook, sheet_name):
        cells = {}
        with workbook.get_sheet_by_name(sheet_name) as sheet:
            for row in sheet.rows():
                for cell in row:
                    if cell.value is not None:
                        cells[cell.address] = cell
        return cells

    def test_register_then_correct_approved_font(self):
        with open_workbook(XLSB, rich_text=True, strike_fonts={7}) as workbook:
            ledger = ApprovalLedger(workbook, workbook_version='v1')
            cells = self._cells(workbook, 'Sheet1')

            # Registration stops before C7 on another sheet ever arrives.
            for address in ('A1', 'B3', 'D4'):
                ledger.register(cells[address])

            a1 = cells['A1'].audit_lookup()
            b3 = cells['B3'].audit_lookup()
            self.assertEqual(a1['display'], TEXT)
            self.assertEqual(a1['lookup'], KEPT)
            self.assertEqual(a1['removed_ranges'], ((3, 4),))
            self.assertEqual(a1['sst_index'], 0)

            # Both cells point at the same shared record and its evidence,
            # while keeping their own cell-level entries.
            self.assertEqual(b3['sst_index'], 0)
            self.assertEqual(b3['runs'], a1['runs'])
            self.assertNotEqual(
                ledger.get_entry('Sheet1', 'A1'),
                ledger.get_entry('Sheet1', 'B3'))
            self.assertEqual(
                ledger.get_entry('Sheet1', 'A1')['address'], 'A1')

            inline = cells['D4'].audit_lookup()
            self.assertIsNone(inline['sst_index'])
            self.assertEqual(inline['display'], TEXT)
            self.assertEqual(inline['lookup'], TEXT)
            self.assertEqual(inline['removed_ranges'], ())
            self.assertEqual(inline['runs'], ((0, 8), (1, 0)))

            # The ordinary plain text column keeps the displayed value.
            self.assertEqual(cells['E4'].audit_lookup()['lookup'], 'PLAIN')

            # Echo is scoped to workbook version, sheet and address.
            self.assertIsNone(ledger.get_entry('Sheet2', 'C7'))

            receipts = ledger.correct_strike_fonts({8})
            self.assertEqual(ledger.approved_fonts, frozenset({8}))
            self.assertEqual(workbook.get_strike_fonts(), frozenset({8}))
            self.assertEqual(len(receipts), 3)
            by_address = {receipt['address']: receipt for receipt in receipts}

            # Jia's B used font 7: A1 and B3 keep B after the correction.
            for address in ('A1', 'B3'):
                receipt = by_address[address]
                self.assertEqual(receipt['previous_lookup'], KEPT)
                self.assertEqual(receipt['updated_lookup'], TEXT)
                self.assertEqual(receipt['previous_ranges'], ((3, 4),))
                self.assertEqual(receipt['updated_ranges'], ())

            # The inline cell's A uses font 8 and is now removed.
            inline_receipt = by_address['D4']
            self.assertEqual(inline_receipt['previous_lookup'], TEXT)
            self.assertEqual(inline_receipt['updated_lookup'], '\U0002000BB')
            self.assertEqual(inline_receipt['updated_ranges'], ((0, 1),))

            # No receipt references the still-unregistered C7.
            self.assertNotIn('C7', by_address)
            self.assertEqual(
                [entry['address'] for entry in ledger.registered_entries()
                 if entry['sheet'] == 'Sheet2'], [])

            # C7 references Yi, whose run is not an approved strike font.
            c7 = self._cells(workbook, 'Sheet2')['C7'].audit_lookup()
            self.assertEqual(c7['sst_index'], 1)
            self.assertEqual(c7['lookup'], TEXT)
            self.assertEqual(c7['removed_ranges'], ())

    def test_disabled_option_and_plain_columns_keep_display(self):
        with open_workbook(XLSB) as workbook:
            cells = self._cells(workbook, 'Sheet1')
            for address in ('A1', 'B3', 'D4', 'E4'):
                audit = cells[address].audit_lookup()
                self.assertEqual(audit['lookup'], audit['display'])
                self.assertEqual(audit['removed_ranges'], ())

    def test_font_correction_is_scoped_to_one_workbook(self):
        with open_workbook(XLSB, rich_text=True, strike_fonts={7}) as first, \
                open_workbook(XLSB, rich_text=True, strike_fonts={7}) as second:
            first.set_strike_fonts({8})
            self.assertEqual(second.get_strike_fonts(), frozenset({7}))
            self.assertEqual(
                second.evaluate_shared_string(0)['lookup'], KEPT)
            self.assertEqual(
                first.evaluate_shared_string(0)['lookup'], TEXT)


if __name__ == '__main__':
    unittest.main()
