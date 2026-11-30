""" Unit tests for revision-aware checksums.

  License::

    MIT License

    Copyright (c) 2015-2025 by Martin Scharrer <martin.scharrer@web.de>

    Permission is hereby granted, free of charge, to any person obtaining a copy of this software
    and associated documentation files (the "Software"), to deal in the Software without
    restriction, including without limitation the rights to use, copy, modify, merge, publish,
    distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
    Software is furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all copies or
    substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
    BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
    NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
    DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

"""
import random
import sys

from crccheck.checksum import Checksum32, ChecksumXor32
from crccheck.revision import (
    Archive, ArchiveLedger, CheckReceipt, Revision, RevisionError, RevisionTable, Window,
    calc, calc_window,
)
from tests import TestCase


ORIGINAL = bytes.fromhex('01 02 03 04 05 06 07 08 09')
REVISED = bytes.fromhex('01 02 03 04 0a 0b 05 06 08 09')


def revised(index):
    index.insert(4, bytes.fromhex('0a 0b'))
    index.delete(6, 7)
    return index


class TestRevisionChecksum(TestCase):

    def test_window_groups_start_at_window(self):
        self.assertEqual(Checksum32.calc_window(ORIGINAL, 1, 9), 0x080A0C0E)
        self.assertEqual(Checksum32.calc_window(ORIGINAL, 1, 9), Checksum32.calc(ORIGINAL[1:9]))
        self.assertEqual(Checksum32.calc_window(ORIGINAL, 2, 9), 0x03040506)
        self.assertEqual(Checksum32.calc_window(ORIGINAL, 2, 9, 'little'), 0x06050403)
        self.assertEqual(ChecksumXor32.calc_window(ORIGINAL, 1, 9, 'little'), 0x0C0C0404)
        self.assertEqual(Checksum32.window(ORIGINAL, 1, 9), Checksum32.calc_window(ORIGINAL, 1, 9))

    def test_example_old_and_new_windows(self):
        index = revised(Archive(ORIGINAL))
        self.assertEqual(index.old, ORIGINAL)
        self.assertEqual(index.new, REVISED)
        for cls, oldvalue, newvalue in (
                (Checksum32, 0x080A0C0E, 0x0D080A12),
                (ChecksumXor32, 0x04040C0C, 0x09060202)):
            with self.subTest(cls=cls.__name__):
                receipt = index.check(cls, (1, 9), version='old')
                self.assertEqual(receipt.value, oldvalue)
                self.assertEqual(receipt.start, 1)
                self.assertEqual(receipt.stop, 9)
                self.assertEqual(receipt.skipped, 0)
                receipt = index.check(cls, (1, 9), version='new')
                self.assertEqual(receipt.value, newvalue)
                self.assertEqual(receipt.start, 1)
                self.assertEqual(receipt.stop, 9)
                self.assertEqual(receipt.skipped, 0)

    def test_example_little_endian(self):
        index = revised(Archive(ORIGINAL))
        self.assertEqual(index.check(Checksum32, (1, 9), 'old', 'little').value, 0x0E0C0A08)
        self.assertEqual(index.check(Checksum32, (1, 9), 'new', 'little').value, 0x120A080D)
        self.assertEqual(index.check(ChecksumXor32, (1, 9), 'old', 'little').value, 0x0C0C0404)
        self.assertEqual(index.check(ChecksumXor32, (1, 9), 'new', 'little').value, 0x02020609)

    def test_example_trailing_partial_group_skipped(self):
        index = revised(Archive(ORIGINAL))
        receipt = index.check(Checksum32, (2, 9), version='new')
        self.assertEqual(receipt.value, 0x03040A0B)
        self.assertEqual(receipt.start, 2)
        self.assertEqual(receipt.stop, 6)
        self.assertEqual(receipt.skipped, 3)
        self.assertEqual(receipt.participating, Window(2, 6))

    def test_revision_is_in_original_coordinates(self):
        index = Archive(ORIGINAL)
        index.insert(4, bytes.fromhex('0a 0b'))
        # The deletion names original index 6 (07), not the post-insert index 6 (05).
        index.delete(6, 7)
        self.assertEqual(index.new, REVISED)
        self.assertNotIn(0x07, index.new)
        self.assertEqual(index.new[6], 0x05)

    def test_replacement_in_first_half_keeps_later_groups(self):
        index = revised(Archive(ORIGINAL))
        # Replace original index 1 (02) in place; it is in the first half of
        # the new [1, 9) query window.
        index.replace(1, 2, bytes.fromhex('ff'))
        self.assertEqual(index.new, bytes.fromhex('01 ff 03 04 0a 0b 05 06 08 09'))
        self.assertEqual(index.check(Checksum32, (1, 9), 'new').value,
                         Checksum32.calc(bytes.fromhex('ff 03 04 0a 0b 05 06 08')))
        # A revision updates the new version; the old volume keeps its byte.
        self.assertEqual(index.check(Checksum32, (1, 9), 'old').value,
                         0x080A0C0E)
        # Both versions independently group from the start of this query window.
        self.assertEqual(index.check(Checksum32, (2, 9), 'new').value,
                         Checksum32.calc(bytes.fromhex('03 04 0a 0b')))
        self.assertEqual(index.check(Checksum32, (2, 9), 'old').value,
                         Checksum32.calc(bytes.fromhex('03 04 05 06')))

    def test_old_volume_still_queryable_after_new_revisions(self):
        index = revised(Archive(ORIGINAL))
        index.replace(0, 1, b'\xaa')
        index.insert(9, b'\xbb')
        self.assertEqual(index.check_old(Checksum32, (1, 9)).value, 0x080A0C0E)
        self.assertEqual(index.check_old(ChecksumXor32, (1, 9)).value, 0x04040C0C)

    def test_receipt_fields(self):
        index = revised(Archive(ORIGINAL))
        receipt = index.check(Checksum32, (1, 9), version='new', byteorder='little')
        self.assertIsInstance(receipt, CheckReceipt)
        self.assertEqual(receipt.version, 'new')
        self.assertEqual(receipt.window, Window(1, 9))
        self.assertEqual(receipt.hex, '120a080d')
        self.assertEqual(receipt.hex(), '120a080d')
        self.assertEqual(receipt.result, receipt.value)
        self.assertEqual(receipt.as_dict()['skipped'], 0)
        self.assertEqual(receipt.byteorder, 'little')
        self.assertEqual(receipt.finalbytes(), bytes.fromhex('120a080d'))
        self.assertEqual(receipt.finalbytes('little'), bytes.fromhex('0d080a12'))

    def test_revision_specs_and_defaults(self):
        table = RevisionTable([
            ('insert', 4, bytes.fromhex('0a 0b')),
            {'op': 'delete', 'start': 6, 'stop': 7},
        ])
        index = Archive(ORIGINAL, table, checksumclass=Checksum32, byteorder='little')
        self.assertEqual(index.new, REVISED)
        self.assertEqual(index((1, 9)).value, 0x120A080D)
        other = Archive(ORIGINAL)
        other.extend([Revision.insert(4, b'\x0a\x0b'), Revision.delete(6, 7)])
        self.assertEqual(other.new, REVISED)

    def test_revision_table_validation(self):
        with self.assertRaises(RevisionError):
            Window(3, 2)
        with self.assertRaises(RevisionError):
            Archive(ORIGINAL).check(Checksum32, (1, 10))
        table = RevisionTable()
        table.insert(4, b'\x0a\x0b')
        table.delete(6, 7)
        with self.assertRaises(RevisionError):
            table.delete(4, 8)
        with self.assertRaises(ValueError):
            Archive(ORIGINAL).check(Checksum32, (0, 4), version='middle')

    def test_calc_helpers(self):
        self.assertEqual(calc(Checksum32, ORIGINAL, [Revision.insert(4, b'\x0a\x0b'),
                                                     Revision.delete(6, 7)],
                              (1, 9), 'new').value, 0x0D080A12)
        self.assertEqual(calc_window(Checksum32, ORIGINAL, 1, 9), 0x080A0C0E)
        self.assertEqual(Checksum32.calc_revision(
            ORIGINAL, [Revision.insert(4, b'\x0a\x0b'), Revision.delete(6, 7)],
            (1, 9), 'new').value, 0x0D080A12)

    def test_ledger_matches_archive_and_naive(self):
        if sys.version_info < (3, 3, 0):  # pragma: no cover
            raise self.skipTest("")
        rng = random.Random(42)
        for _ in range(30):
            length = rng.randrange(0, 64)
            data = bytes(rng.randrange(256) for _ in range(length))
            cuts = sorted(rng.sample(range(length + 1), min(length + 1, 4)))
            revisions = []
            for low, high in zip(cuts[::2], cuts[1::2]):
                if rng.randrange(2):
                    revisions.append(Revision.delete(low, high))
                else:
                    revisions.append(Revision.replace(low, high, bytes(
                        rng.randrange(256) for _ in range(rng.randrange(0, 4)))))
            archive = Archive(data, revisions)
            ledger = ArchiveLedger(data, revisions)
            self.assertEqual(ledger.new, archive.new)
            for cls in (Checksum32, ChecksumXor32):
                for byteorder in ('big', 'little'):
                    for version, stream in (('old', data), ('new', archive.new)):
                        for _ in range(5):
                            start = rng.randrange(len(stream) + 1)
                            stop = rng.randrange(start, len(stream) + 1)
                            chunk = stream[start:stop]
                            usable = len(chunk) - len(chunk) % 4
                            expected = cls.calc(chunk[:usable], byteorder=byteorder)
                            self.assertEqual(
                                archive.check(cls, (start, stop), version, byteorder).value,
                                expected)
                            self.assertEqual(
                                ledger.check(cls, (start, stop), version, byteorder).value,
                                expected)

    def test_ledger_does_not_reread_original_tail(self):
        if sys.version_info < (3, 3, 0):  # pragma: no cover
            raise self.skipTest("")
        data = bytes(range(256)) * 64
        ledger = ArchiveLedger(data)
        self.assertEqual(ledger.bytes_read, len(data))
        before = ledger.bytes_read
        ledger.replace(100, 104, b'\x00\x01\x02\x03')
        # Only the replaced bytes need a second forward read.
        self.assertEqual(ledger.bytes_read - before, 4)
        self.assertEqual(ledger.check(Checksum32, (100, 104)).value,
                         Checksum32.calc(b'\x00\x01\x02\x03'))
        self.assertEqual(ledger.bytes_read - before, 4)
        # A short query must not read the untouched long prefix.
        before = ledger.bytes_read
        self.assertEqual(ledger.check(Checksum32, (10000, 10004)).value,
                         Checksum32.calc(data[10000:10004]))
        self.assertEqual(ledger.bytes_read, before)

    def test_ledger_short_query_does_not_walk_whole_window(self):
        if sys.version_info < (3, 3, 0):  # pragma: no cover
            raise self.skipTest("")
        data = bytes(range(256)) * 64
        ledger = ArchiveLedger(data)
        ledger.replace(0, 4, b'\xff\xff\xff\xff')
        before = ledger.bytes_read
        ledger.check(Checksum32, (4, 16000))
        # Cached group totals cover the interior; only edge fragments are read.
        self.assertLess(ledger.bytes_read - before, 32)

    def test_multiple_insertions_at_same_original_position(self):
        index = Archive(ORIGINAL)
        index.insert(4, b'\x0a')
        index.insert(4, b'\x0b')
        self.assertEqual(index.new, bytes.fromhex('01 02 03 04 0a 0b 05 06 07 08 09'))
        # Original [4, 7) selects original 05 06 07; inserted bytes at its
        # start boundary stay outside it.
        self.assertEqual(index.map_window((4, 7)), Window(6, 9))
        self.assertEqual(index.data('new', (4, 7), 'original'), bytes.fromhex('05 06 07'))

    def test_ledger_unrelated_edit_keeps_earlier_result(self):
        ledger = ArchiveLedger(ORIGINAL)
        ledger.insert(4, bytes.fromhex('0a 0b'))
        before = ledger.check(Checksum32, (1, 5)).value
        ledger.delete(6, 7)
        self.assertEqual(ledger.check(Checksum32, (1, 5)).value, before)

    def test_whole_volume_calc_still_works(self):
        index = revised(Archive(ORIGINAL))
        self.assertEqual(Checksum32.calc(ORIGINAL), 0x06080A0C)
        self.assertEqual(index.check(Checksum32, (0, 9), 'old').value,
                         Checksum32.calc(ORIGINAL))
        self.assertEqual(index.check(Checksum32, (0, 10), 'new').value,
                         Checksum32.calc(REVISED))
        self.assertEqual(index.data('new'), REVISED)
        self.assertEqual(index.data('new', coordinates='version'), REVISED)
