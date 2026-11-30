# Copyright (c) 2026, Ilan Schnell; All Rights Reserved
# bitarray is published under the PSF license.
#
# Author: Ilan Schnell
"""
Tests for bitarray.inspection module
"""
import copy
import pickle
import unittest

from bitarray import bitarray, frozenbitarray
from bitarray.inspection import (
    Page, Batch, Report, page,
    PASSED, FAILED, PENDING,
)
from bitarray.test_bitarray import Util


def bits(s):
    "Build a big-endian bitarray from a compact string without whitespace."
    return bitarray(s.replace(' ', ''))


class PageTests(unittest.TestCase, Util):

    def test_basic(self):
        p = Page(100, bits('11111'), bits('10110'))
        self.assertEqual(p.start, 100)
        self.assertEqual(p.stop, 105)
        self.assertEqual(p.nbits, 5)
        self.assertEqual(p.length, 5)
        self.assertEqual(p.coverage, (100, 105))
        self.assertEqual(p.devices(), range(100, 105))
        self.assertTrue(p.contains(100))
        self.assertTrue(p.contains(104))
        self.assertFalse(p.contains(105))
        self.assertFalse(p.contains(99))
        self.assertEqual(p.endian if hasattr(p, 'endian') else 'big', 'big')
        self.assertEqual(p.inspected.to01(), '11111')
        self.assertEqual(p.value.to01(), '10110')

    def test_status(self):
        p = Page(10, bits('110'), bits('100'))
        self.assertEqual(p.status(10), PASSED)
        self.assertEqual(p.status(11), FAILED)
        self.assertEqual(p.status(12), PENDING)
        self.assertIsNone(p.status(9))
        self.assertIsNone(p.status(13))

    def test_value_one_uninspected_is_pending(self):
        # value bit 1 but inspected bit 0  ->  pending
        p = Page(0, bits('01'), bits('01'))
        self.assertEqual(p.status(0), PENDING)
        self.assertEqual(p.status(1), PASSED)
        b = Batch([p])
        self.assertEqual(b.status(0), PENDING)

    def test_trailing_stale_bits_do_not_add_coverage(self):
        # 5 valid devices; remaining bits of the byte are stale 1s
        insp = int('11111' + '111', 2).to_bytes(1, 'big')
        val = int('10110' + '111', 2).to_bytes(1, 'big')
        p = Page.frombytes(100, insp, val, nbits=5)
        self.assertEqual(p.nbits, 5)
        self.assertEqual(p.stop, 105)
        self.assertEqual(p.inspected.to01(), '11111')
        self.assertEqual(p.value.to01(), '10110')
        b = Batch([p])
        self.assertFalse(b.covered(105))
        with self.assertRaises(KeyError):
            b.status(105)

    def test_bit_order_is_per_page(self):
        # little-endian page: first stored bit is the lowest bit of byte
        p = Page.frombytes(104, b'\x06', b'\x01', nbits=4, endian='little')
        self.assertEqual(p.inspected.to01(), '0110')
        self.assertEqual(p.value.to01(), '1000')
        # big-endian page with the same bytes reads them the other way
        q = Page.frombytes(104, b'\x06', b'\x01', nbits=4, endian='big')
        self.assertEqual(q.inspected.to01(), '0000')
        self.assertEqual(q.value.to01(), '0000')

    def test_placeholder_word(self):
        # a page's inspection bitmap may have extra word bits beyond the
        # byte boundary; nbits keeps the coverage exact
        a = Page.frombytes(0, b'\xff\xff', b'\xff\xff', nbits=9)
        self.assertEqual(a.nbits, 9)
        self.assertEqual(a.stop, 9)
        self.assertEqual(a.status(8), PASSED)
        self.assertIsNone(a.status(9))

    def test_frombytes(self):
        p = Page.frombytes(5, b'\x0f', b'\x0c', nbits=4, endian='little')
        self.assertEqual(p.start, 5)
        self.assertEqual(p.inspected.to01(), '1111')
        self.assertEqual(p.value.to01(), '0011')
        q = page(5, b'\xf0', b'\x30', nbits=4, endian='big')
        self.assertEqual(p, q)

    def test_frombytes_errors(self):
        for endian in ('', 'middle', 0, None):
            self.assertRaises(ValueError, Page.frombytes, 0, b'\xff',
                              b'\xff', endian=endian)
        self.assertRaises(ValueError, Page.frombytes, 0, b'\xff', b'\xff',
                          nbits=9)
        self.assertRaises(ValueError, Page.frombytes, 0, b'\xff', b'\xff',
                          nbits=0)
        self.assertRaises(ValueError, Page.frombytes, 0, b'\xff', b'\xff',
                          nbits=-1)
        self.assertRaises(TypeError, Page.frombytes, 0, 'ff', b'\xff')
        self.assertRaises(TypeError, Page.frombytes, 0, b'\xff', 255)

    def test_errors(self):
        self.assertRaises(TypeError, Page, '100', bits('1'), bits('1'))
        self.assertRaises(TypeError, Page, 100, '1', '1')
        self.assertRaises(ValueError, Page, 100, bits('11'), bits('1'))
        self.assertRaises(ValueError, Page, 100, bits(''), bits(''))
        self.assertRaises(TypeError, Page, True, bits('1'), bits('1'))

    def test_negative_start(self):
        p = Page(-3, bits('11'), bits('10'))
        self.assertEqual(p.start, -3)
        self.assertEqual(p.status(-3), PASSED)
        self.assertEqual(p.status(-2), FAILED)

    def test_immutable(self):
        p = Page(0, bits('1'), bits('1'))
        with self.assertRaises(AttributeError):
            p.start = 1
        with self.assertRaises(AttributeError):
            p.nbits = 1

    def test_equality_hash(self):
        a = Page(0, bits('101'), bits('011'))
        b = Page(0, bits('101'), bits('011'))
        c = Page(1, bits('101'), bits('011'))
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertEqual(hash(a), hash(b))
        self.assertNotEqual(a, 42)

    def test_pickle_and_copy(self):
        p = Page(7, bits('101'), bits('110'))
        for q in (pickle.loads(pickle.dumps(p)), copy.deepcopy(p)):
            self.assertEqual(q, p)
            self.assertEqual(hash(q), hash(p))

    def test_does_not_alias_input(self):
        insp = bits('111')
        val = bits('101')
        p = Page(0, insp, val)
        insp[1] = 0
        val[1] = 0
        self.assertEqual(p.inspected.to01(), '111')
        self.assertEqual(p.value.to01(), '101')
        self.assertTrue(p.inspected.readonly)

    def test_repr(self):
        p = Page(7, bits('10'), bits('11'))
        self.assertEqual(repr(p), "Page(7, frozenbitarray('10'), "
                                  "frozenbitarray('11'))")

    def test_rebase(self):
        p = Page(0, bits('101'), bits('110'))
        q = p.rebase(100)
        self.assertEqual(q.start, 100)
        self.assertEqual(q.inspected, p.inspected)
        self.assertEqual(q.value, p.value)
        self.assertEqual(q.status(101), p.status(1))

    def test_tobytes(self):
        p = Page.frombytes(0, b'\x0f', b'\x0c', nbits=4, endian='little')
        self.assertEqual(p.tobytes(), (b'\xf0', b'\x30'))


class BatchTests(unittest.TestCase, Util):

    def setUp(self):
        # page 1: devices 100..104, big-endian; trailing byte bits are stale
        insp = int('11111' + '111', 2).to_bytes(1, 'big')
        val = int('11111' + '111', 2).to_bytes(1, 'big')
        self.p1 = Page.frombytes(100, insp, val, nbits=5)
        # page 2: devices 104..107, opposite bit order; 104 has value 1 but
        # is not inspected, so the inspected result of page 1 is used
        self.p2 = Page.frombytes(104, b'\x06', b'\x03', nbits=4,
                                 endian='little')

    def test_no_parent_requires_page(self):
        self.assertRaises(ValueError, Batch, [])
        self.assertRaises(TypeError, Batch, [Page, ])
        self.assertRaises(TypeError, Batch, [('x',)])
        self.assertRaises(TypeError, Batch, [], parent='x')

    def test_statuses(self):
        b = Batch([self.p1, self.p2])
        self.assertEqual(b.status(100), PASSED)
        self.assertEqual(b.status(101), PASSED)
        self.assertEqual(b.status(102), PASSED)
        self.assertEqual(b.status(103), PASSED)
        self.assertEqual(b.status(104), PASSED)   # falls back to page 1
        self.assertEqual(b.status(105), PASSED)   # page 2 inspected+value
        self.assertEqual(b.status(106), FAILED)   # page 2 inspected, value 0
        self.assertEqual(b.status(107), PENDING)

    def test_overlap_value_bit_does_not_hide_inspected(self):
        # page 2 records 104 with value 1 and inspected 0; page 1 passed it
        b = Batch([self.p1, self.p2])
        self.assertEqual(self.p2.status(104), PENDING)
        self.assertEqual(b.status(104), PASSED)

    def test_later_inspected_overrides_earlier(self):
        # a later inspected result replaces the earlier one, even a failure
        p3 = Page(104, bits('1111'), bits('0000'))
        b = Batch([self.p1, self.p2, p3])
        self.assertEqual(b.status(104), FAILED)
        self.assertEqual(b.status(105), FAILED)

    def test_newer_version_overrides_regardless_of_start(self):
        # An old page covers 100..110; a newer correction page covers only
        # 100..101 and starts before it.  The newer page must win.
        old = Page(100, bits('1' * 11), bits('1' * 11))
        b = Batch([old])
        self.assertEqual(b.status(100), PASSED)
        newer = Page(100, bits('10'), bits('00'))
        c = b.derive([newer])
        self.assertEqual(c.status(100), FAILED)
        self.assertEqual(c.status(101), PASSED)   # untouched by correction
        self.assertEqual(c.status(110), PASSED)

    def test_uncovered_gap_not_fabricated(self):
        b = Batch([self.p1, self.p2])
        for d in (99, 108, 109, 150):
            self.assertFalse(b.covered(d))
            with self.assertRaises(KeyError):
                b.status(d)
            self.assertIsNone(b.index(d))
        # a range spanning the gap counts only real devices
        self.assertEqual(b.counts(95, 200), b.counts())
        self.assertEqual(b.counts(95, 110), b.counts())
        self.assertEqual(b.counts(95, 110), (6, 1, 1))

    def test_pages_given_out_of_order(self):
        a = Batch([self.p1, self.p2])
        b = Batch([self.p2, self.p1])
        self.assertEqual(a.status_map(), b.status_map())

    def test_rank_and_select(self):
        b = Batch([self.p1, self.p2])
        passed = [100, 101, 102, 103, 104, 105]
        self.assertEqual(b.passed_count(), len(passed))
        for k, d in enumerate(passed, 1):
            self.assertEqual(b.index(d), k)
            self.assertEqual(b.device_at(k), d)
        for alias in ('rank', 'ordinal', 'passed_index', 'pass_index'):
            self.assertEqual(getattr(b, alias)(102), 3)
        for alias in ('select', 'kth_passed', 'passed_device_at'):
            self.assertEqual(getattr(b, alias)(3), 102)
        self.assertIsNone(b.index(106))
        self.assertIsNone(b.index(999))
        self.assertRaises(ValueError, b.device_at, 0)
        self.assertRaises(IndexError, b.device_at, 7)
        self.assertRaises(TypeError, b.device_at, '1')

    def test_counts(self):
        b = Batch([self.p1, self.p2])
        self.assertEqual(b.counts(), (6, 1, 1))
        self.assertEqual(b.counts(100, 104), (5, 0, 0))
        self.assertEqual(b.counts(104, 107), (2, 1, 1))
        self.assertEqual(b.counts(106, 106), (0, 1, 0))
        self.assertEqual(b.counts(200, 210), (0, 0, 0))
        self.assertEqual(b.counts(107, 100), (0, 0, 0))
        self.assertEqual(b.count_passed(100, 107), 6)
        self.assertEqual(b.count_failed(100, 107), 1)
        self.assertEqual(b.count_pending(100, 107), 1)

    def test_status_map(self):
        b = Batch([self.p1, self.p2])
        m = b.status_map()
        self.assertEqual(sorted(m), list(range(100, 108)))
        self.assertEqual(b.status_map(102, 105),
                         {102: PASSED, 103: PASSED, 104: PASSED,
                          105: PASSED})

    def test_empty_range(self):
        b = Batch([self.p1])
        self.assertEqual(b.status_map(200, 300), {})
        self.assertEqual(b.counts(200, 300), (0, 0, 0))

    def test_page_of(self):
        b = Batch([self.p1, self.p2])
        self.assertIs(b.page_of(103), self.p1)
        # 104 falls back to page 1, which holds its inspected result
        self.assertIs(b.page_of(104), self.p1)
        self.assertIs(b.page_of(105), self.p2)
        self.assertRaises(KeyError, b.page_of, 108)

    def test_errors(self):
        b = Batch([self.p1])
        self.assertRaises(TypeError, b.status, '100')
        self.assertRaises(TypeError, b.status, 1.0)
        self.assertRaises(TypeError, b.index, None)
        self.assertRaises(TypeError, b.covered, True)

    def test_repr(self):
        b = Batch([self.p1], name='v1')
        self.assertIn('1 pages', repr(b))
        self.assertIn("name='v1'", repr(b))

    def test_alias_shares_pages(self):
        b = Batch([self.p1, self.p2])
        c = b.alias('handoff')
        self.assertEqual(c.status_map(), b.status_map())
        self.assertEqual(c.pages, b.pages)
        self.assertIs(c.parent, b)
        self.assertEqual(c.version, 1)
        self.assertEqual(c.name, 'handoff')

    def test_parent_pages_are_shared_not_copied(self):
        b = Batch([self.p1, self.p2])
        c = b.derive([Page(108, bits('1'), bits('1'))], name='v2')
        # the unchanged pages are the very same objects
        self.assertIs(c.pages[0], b.pages[0])
        self.assertIs(c.pages[1], b.pages[1])
        self.assertNotEqual(c.pages[0], c.pages[2])
        self.assertEqual(c.status(108), PASSED)
        self.assertEqual(b.status_map(), b.__class__(
            [self.p1, self.p2]).status_map())

    def test_correction_does_not_decode_other_pages(self):
        # Build roughly a hundred pages, then correct a few devices.  The
        # derived version must reuse the unchanged page objects, so no new
        # bitmaps are built for them.
        pages = [Page(100 + 10 * k,
                      frozenbitarray(bits('1' * 10)),
                      frozenbitarray(bits('1' * 10)))
                 for k in range(100)]
        b = Batch(pages)
        corrected = [Page(500, bits('1111111111'), bits('0000000000')),
                     Page(700, bits('1111111111'), bits('0000000000'))]
        c = b.derive(corrected, name='few-corrections')
        self.assertEqual(len(c.pages), 102)
        unchanged = [p for p in pages if p.start not in (500, 700)]
        for p in unchanged:
            self.assertIn(p, c.pages)
            self.assertTrue(any(p is q for q in c.pages))
        self.assertEqual(c.status(500), FAILED)
        self.assertEqual(c.status(501), FAILED)
        self.assertEqual(c.status(495), PASSED)
        self.assertEqual(b.status(500), PASSED)

    def test_revoke(self):
        b = Batch([self.p1, self.p2], name='old')
        self.assertEqual(b.status(101), PASSED)
        self.assertEqual(b.index(101), 2)
        self.assertEqual(b.index(104), 5)
        c = b.derive(revoked=[101], name='new')
        self.assertEqual(c.status(101), PENDING)
        self.assertIsNone(c.index(101))
        self.assertEqual(c.index(104), 4)
        self.assertEqual(c.device_at(4), 104)
        # the old version keeps its own ordinals
        self.assertEqual(b.index(104), 5)
        self.assertEqual(b.device_at(5), 104)
        self.assertEqual(c.counts(), (5, 1, 2))

    def test_revoke_is_inherited(self):
        b = Batch([self.p1], revoked=[101])
        c = b.derive([Page(200, bits('1'), bits('1'))])
        self.assertEqual(c.status(101), PENDING)
        self.assertIn(101, c.revoked)

    def test_revoke_uncovered_does_not_add_device(self):
        b = Batch([self.p1])
        c = b.derive(revoked=[999])
        self.assertFalse(c.covered(999))
        self.assertRaises(KeyError, c.status, 999)
        self.assertEqual(c.counts(900, 1000), (0, 0, 0))
        self.assertEqual(c.status_map(900, 1000), {})

    def test_revoke_errors(self):
        b = Batch([self.p1])
        self.assertRaises(TypeError, b.derive, revoked=['1'])
        self.assertRaises(TypeError, b.derive, revoked=[True])

    def test_history(self):
        a = Batch([self.p1])
        b = a.derive([self.p2], name='v1')
        c = b.alias('v2')
        self.assertEqual([x.name for x in c.history()], ['v2', 'v1', None])
        self.assertEqual(c.version, 2)

    def test_immutable(self):
        b = Batch([self.p1])
        with self.assertRaises(AttributeError):
            b.name = 'x'
        self.assertRaises(AttributeError, setattr, b, '_pages', ())

    def test_pickle_and_copy(self):
        b = Batch([self.p1], name='v0')
        c = b.derive([self.p2], revoked=[101], name='v1')
        for obj in (b, c):
            clones = (pickle.loads(pickle.dumps(obj)), copy.deepcopy(obj))
            for cloned in clones:
                self.assertEqual(cloned.status_map(), obj.status_map())
                self.assertEqual(cloned.revoked, obj.revoked)
                self.assertEqual(cloned.name, obj.name)
                self.assertEqual(cloned.version, obj.version)


class ReportTests(unittest.TestCase, Util):

    def setUp(self):
        insp = int('11111' + '111', 2).to_bytes(1, 'big')
        val = int('11111' + '111', 2).to_bytes(1, 'big')
        self.b = Batch([
            Page.frombytes(100, insp, val, nbits=5),
            Page.frombytes(104, b'\x06', b'\x03', nbits=4, endian='little'),
        ])

    def test_counts(self):
        r = self.b.report()
        self.assertEqual(r.counts(), (6, 1, 1))
        self.assertEqual((r.passed, r.failed, r.pending), (6, 1, 1))
        self.assertEqual(r.first, 100)
        self.assertEqual(r.last, 107)

    def test_range(self):
        r = self.b.report(101, 105)
        self.assertEqual(r.counts(), (5, 0, 0))
        self.assertEqual(list(r.devices()), [101, 102, 103, 104, 105])
        self.assertEqual(r.status(106), None)
        self.assertEqual(r.status(101), PASSED)

    def test_rank_select(self):
        r = self.b.report()
        self.assertEqual(r.index(104), 5)
        self.assertEqual(r.device_at(5), 104)
        self.assertEqual([r.device_at(k) for k in range(1, 7)],
                         [100, 101, 102, 103, 104, 105])
        small = self.b.report(102, 104)
        self.assertEqual(small.index(104), 3)
        self.assertEqual(small.device_at(1), 102)
        self.assertIsNone(small.index(101))
        self.assertRaises(IndexError, small.device_at, 4)

    def test_passed_devices(self):
        self.assertEqual(self.b.report().passed_devices(),
                         [100, 101, 102, 103, 104, 105])

    def test_status_map_copy(self):
        m = self.b.report().status_map()
        m[100] = FAILED
        self.assertEqual(self.b.report().status(100), PASSED)

    def test_immutable(self):
        r = self.b.report()
        with self.assertRaises(AttributeError):
            r.first = 0

    def test_errors(self):
        self.assertRaises(TypeError, Report, 'x')
        self.assertRaises(TypeError, Report, self.b, '100')
        self.assertRaises(TypeError, self.b.report(), 1)
        self.assertRaises(TypeError, self.b.report().index, '1')
        self.assertRaises(ValueError, self.b.report().device_at, 0)

    def test_repr(self):
        self.assertIn('Report(', repr(self.b.report()))


class ScenarioTests(unittest.TestCase, Util):
    """The documented scenario, end to end."""

    def test_request_scenario(self):
        # First page: 5 devices starting at 100, stored big-endian, with
        # stale 1s after the 5 valid bits.
        old_insp = int('11111' + '111', 2).to_bytes(1, 'big')
        old_val = int('11111' + '111', 2).to_bytes(1, 'big')
        p_first = Page.frombytes(100, old_insp, old_val, nbits=5)
        # Second page: starts at 104, opposite bit order.  Device 104 has
        # its value bit set but is not inspected.
        p_second = Page.frombytes(104, b'\x06', b'\x03', nbits=4,
                                  endian='little')
        delivered = Batch([p_first, p_second], name='delivered')

        # 104 already passed on the first page, so it remains passed.
        self.assertEqual(delivered.status(104), PASSED)
        self.assertEqual(delivered.index(104), 5)
        self.assertEqual(delivered.device_at(5), 104)

        # A separate slip revokes 101 explicitly.
        current = delivered.derive(revoked=[101], name='current')
        self.assertEqual(current.status(101), PENDING)
        # 104's pass ordinal shifts because 101 is no longer passed
        self.assertEqual(current.index(104), 4)
        self.assertEqual(current.device_at(4), 104)

        # The earlier version delivered to the team still resolves 104 at
        # its original ordinal.
        self.assertEqual(delivered.device_at(5), 104)
        self.assertEqual(delivered.index(104), 5)

        # Uncovered device numbers between pages are never invented.
        self.assertFalse(current.covered(108))
        self.assertEqual(current.counts(100, 1000),
                         current.counts(100, 107))

    def test_daily_report(self):
        p1 = Page(0, bits('1111'), bits('1010'))
        p2 = Page(4, bits('1100'), bits('1100'))
        b = Batch([p1, p2])
        r = b.report(0, 7)
        self.assertEqual(r.counts(), (4, 2, 2))
        self.assertEqual(r.index(5), 4)
        self.assertEqual(r.device_at(4), 5)


if __name__ == '__main__':
    unittest.main()
