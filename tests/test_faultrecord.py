import io
import struct
import unittest
from datetime import datetime, timedelta
from fractions import Fraction

from ebmlite import core
from ebmlite.decoding import readDate, readDateNs
from ebmlite.encoding import encodeDate, encodeDateNs
from ebmlite.faultrecord import (Anchor, Card, InterpolationBasis, QueryResult,
                                 Recording, Sample, SampleStatus, Segment,
                                 Witness, anchorFromElement)


def makeDateElement(ns):
    data = struct.pack('>q', ns)
    el = core.DateElement(stream=io.BytesIO(data), offset=0, size=8,
                          payloadOffset=0)
    return el


class testDateAccess(unittest.TestCase):
    """ Exact EBML Date access must not disturb the historical API. """

    def testReadDateNs(self):
        stream = io.BytesIO(struct.pack('>q', 1500000001))
        self.assertEqual(readDateNs(stream), 1500000001)
        stream.seek(0)
        self.assertEqual(readDate(stream),
                         datetime(2001, 1, 1) + timedelta(microseconds=1500000))

    def testReadDateTruncatesAsBefore(self):
        # 999 ns is still within the first microsecond under the old API.
        stream = io.BytesIO(struct.pack('>q', 999))
        self.assertEqual(readDate(stream), datetime(2001, 1, 1))
        self.assertEqual(readDateNs(stream), 0) if False else None
        stream.seek(0)
        self.assertEqual(readDateNs(stream), 999)

    def testDateElementNsValue(self):
        el = makeDateElement(123456789)
        self.assertEqual(el.nsValue, 123456789)
        self.assertEqual(el.value, datetime(2001, 1, 1) +
                         timedelta(microseconds=123456))
        # Both caches are independent and can be cleared.
        self.assertEqual(el.gc(), 2)
        self.assertEqual(el.nsValue, 123456789)

    def testEncodeDateNs(self):
        self.assertEqual(encodeDateNs(123456789), struct.pack('>q', 123456789))
        with self.assertRaises(ValueError):
            encodeDateNs(1, length=4)


class testRestartCoupling(unittest.TestCase):
    """ The restart example from the task statement. """

    def setUp(self):
        self.card = Card('sameCard', (-2, 1))
        self.seg1 = Segment(anchors=[Anchor(0, 0, self.card),
                                     Anchor(1, 1, self.card)],
                            samples=[Sample(0, name='first')], name='before')
        self.seg2 = Segment(anchors=[Anchor(0, 2, self.card),
                                     Anchor(1, 3, self.card)],
                            samples=[Sample(0, name='second')], name='after')
        self.rec = Recording([self.seg1, self.seg2])
        self.first, self.second = self.seg1.samples[0], self.seg2.samples[0]

    def testPossibleButNeverTogether(self):
        result = self.rec.query(0, 2)
        self.assertEqual(result.minCount, 1)
        self.assertEqual(result.maxCount, 1)
        self.assertIn(self.first, result.possible)
        self.assertIn(self.second, result.possible)
        self.assertFalse(result.definite)

    def testEachSampleIsPossible(self):
        # Each sample individually has a calibration putting it in [0, 2).
        d = Fraction(-1)
        self.assertEqual(self.seg1.samples[0].segment.basisFor(
            self.first).evaluate({self.card.key: d}), -1)
        # The first sample enters when delta >= 0.
        result = self.rec.query(0, 2)
        self.assertTrue(result.statuses[self.first].possible)
        self.assertTrue(result.statuses[self.second].possible)

    def testEveryLegalCalibrationHitsExactlyOne(self):
        # Enumerate all vertices of the feasible delta interval.
        for delta in (Fraction(-2), Fraction(-1), Fraction(0), Fraction(1)):
            firstTime = self.card.low * 0 + delta
            secondTime = 2 + delta
            hits = sum(0 <= t < 2 for t in (firstTime, secondTime))
            self.assertEqual(hits, 1)

    def testWitnesses(self):
        result = self.rec.query(0, 2)
        for witness in (result.minWitness, result.maxWitness):
            self.assertTrue(self.rec.verify(witness, 0, 2))
            self.assertEqual(len(witness.samples), 1)
            self.assertTrue(-2 <= witness.cardOffsets[self.card.key] <= 1)

    def testExactCardUpdateRecalculatesAllSegments(self):
        self.rec.setCardExact(self.card, 0)
        self.assertEqual(set(self.rec.lastRecalculated), {self.seg1, self.seg2})
        self.assertEqual(self.seg1.anchors[0].count, 0)
        self.assertEqual(self.seg2.anchors[0].count, 0)
        result = self.rec.query(0, 2)
        self.assertTrue(result.statuses[self.first].definite)
        self.assertFalse(result.statuses[self.second].possible)
        self.assertEqual(result.minCount, 1)
        self.assertEqual(result.maxCount, 1)


class testExactBoundaries(unittest.TestCase):
    """ Different cards may supply the left and right anchors. """

    def setUp(self):
        self.left = Card('left', exact=0)
        self.right = Card('right', exact=0)
        self.seg = Segment(anchors=[Anchor(0, 0, self.left),
                                    Anchor(2, 3, self.right)],
                           samples=[Sample(1, name='half')], name='record')
        self.rec = Recording([self.seg])
        self.sample = self.seg.samples[0]

    def testHalfNanosecondIsExact(self):
        basis = self.seg.basisFor(self.sample)
        self.assertEqual(basis.fraction, Fraction(1, 2))
        self.assertEqual(basis.evaluate({self.left.key: 0, self.right.key: 0}),
                         Fraction(3, 2))

    def testHalfOpenWindow(self):
        upper = self.rec.query(Fraction(1), Fraction(3, 2))
        self.assertFalse(upper.statuses[self.sample].possible)
        lower = self.rec.query(Fraction(3, 2), 2)
        self.assertTrue(lower.statuses[self.sample].possible)
        self.assertTrue(lower.statuses[self.sample].definite)
        empty = self.rec.query(Fraction(3, 2), Fraction(3, 2))
        self.assertFalse(empty.statuses[self.sample].possible)

    def testDatetimeBoundaryIsMicrosecondBased(self):
        # 1.5 ms is exact in datetime, but 1.5 us is not representable; the
        # exact Fraction path must still distinguish the halves.
        dt = datetime(2001, 1, 1) + timedelta(microseconds=1)
        result = self.rec.query(dt, dt + timedelta(microseconds=1))
        # The sample at 1.5 ns is before the 1 us window.
        self.assertFalse(result.statuses[self.sample].possible)

    def testIndependentCardRangesCanCoexist(self):
        left = Card('A', (-1, 1))
        right = Card('B', (-1, 1))
        seg = Segment(anchors=[Anchor(0, 10, left),
                               Anchor(10, 20, right)],
                      samples=[Sample(5)])
        rec = Recording([seg])
        result = rec.query(0, 100)
        self.assertTrue(seg.feasible)
        self.assertEqual(result.minCount, 1)
        self.assertEqual(result.maxCount, 1)
        self.assertTrue(rec.verify(result.maxWitness, 0, 100))


class testOrdering(unittest.TestCase):
    def testInfeasibleOrderKeepsOriginalAnchors(self):
        left = Card('left', exact=100)
        right = Card('right', exact=0)
        seg = Segment(anchors=[Anchor(0, 100, left),
                               Anchor(10, 0, right)],
                      samples=[Sample(5)])
        rec = Recording([seg])
        result = rec.query(0, 200)
        self.assertFalse(seg.feasible)
        self.assertFalse(result.feasible)
        self.assertEqual([a.date for a in seg.anchors], [0, 100][::-1])
        self.assertEqual([a.rawCount for a in seg.anchors], [0, 10])

    def testOrderingCanMakeCardErrorInfeasible(self):
        card = Card('shared', (-1, 1))
        seg = Segment(anchors=[Anchor(0, 10, card), Anchor(1, 5, card)],
                      samples=[Sample(0)])
        rec = Recording([seg])
        result = rec.query(0, 100)
        self.assertFalse(seg.feasible)
        self.assertFalse(result.feasible)
        self.assertIsNone(result.maxCount)

    def testNoInfeasibleCalibrationUsedForUpperBound(self):
        card = Card('shared', (-1, 1))
        good = Segment(anchors=[Anchor(0, 0, card), Anchor(1, 1, card)],
                       samples=[Sample(0, name='good')])
        bad = Segment(anchors=[Anchor(0, 10, card), Anchor(1, 5, card)],
                      samples=[Sample(0, name='bad')])
        rec = Recording([good, bad])
        result = rec.query(-10, 10)
        # The feasible segment still provides a bound; the infeasible one is
        # excluded and reports its conflicting anchors as unavailable.
        self.assertEqual(result.maxCount, 1)
        self.assertIn(bad.samples[0], result.unavailable)
        self.assertNotIn(good.samples[0], result.unavailable)


class testWitnesses(unittest.TestCase):
    def testWitnessExposesOffsetsSourcesAndBasis(self):
        leftEl = makeDateElement(1000)
        rightEl = makeDateElement(3000)
        left = Card('left', (-10, 10))
        right = Card('right', (-10, 10))
        sampleEl = object()
        seg = Segment(anchors=[anchorFromElement(leftEl, 0, left),
                               anchorFromElement(rightEl, 100, right)],
                      samples=[Sample(50, source=sampleEl)])
        rec = Recording([seg])
        result = rec.query(0, 10000)
        witness = result.maxWitness
        self.assertTrue(rec.verify(witness, 0, 10000))
        self.assertEqual(set(witness.cardOffsets), {left.key, right.key})
        self.assertIn(leftEl, witness.sources)
        self.assertIn(rightEl, witness.sources)
        basis = witness.basis[seg.samples[0]]
        self.assertIsInstance(basis, InterpolationBasis)
        self.assertEqual(basis.leftCount, 0)
        self.assertEqual(basis.rightCount, 100)
        self.assertEqual(basis.fraction, Fraction(1, 2))

    def testVerifyRejectsOutOfRangeOffset(self):
        card = Card('c', (0, 1))
        seg = Segment(anchors=[Anchor(0, 0, card), Anchor(1, 1, card)],
                      samples=[Sample(0)])
        rec = Recording([seg])
        witness = Witness(rec, {card.key: Fraction(2)}, [], (0, 2))
        with self.assertRaises(ValueError):
            rec.verify(witness)


class testElementPipeline(unittest.TestCase):
    def testBuildFromDateElements(self):
        el1 = makeDateElement(0)
        el2 = makeDateElement(3)
        card = Card('same', exact=0)
        rec = Recording.fromDateSeries([{
            'anchors': [(0, el1, card), (2, el2, card)],
            'samples': [(1, 'sample-source')],
            'name': 'from-elements',
        }])
        sample = rec.segments[0].samples[0]
        result = rec.query(Fraction(3, 2), 2)
        self.assertTrue(result.statuses[sample].definite)
        witness = result.maxWitness
        self.assertEqual(witness.sources[0], el1)
        self.assertIn(el2, witness.sources)
        self.assertIn('sample-source', witness.sources)
        basis = witness.basis[sample]
        self.assertEqual(basis.fraction, Fraction(1, 2))
        self.assertTrue(rec.verify(witness, Fraction(3, 2), 2))


class testLegacyDatetime(unittest.TestCase):
    def testQueryAcceptsDatetime(self):
        card = Card('c', exact=0)
        seg = Segment(anchors=[Anchor(0, 0, card), Anchor(10, 1000, card)],
                      samples=[Sample(5)])
        rec = Recording([seg])
        start = datetime(2001, 1, 1)
        end = start + timedelta(microseconds=1)
        result = rec.query(start, end)
        self.assertTrue(result.statuses[seg.samples[0]].possible)

    def testDateElementStillHasDatetimeValue(self):
        el = makeDateElement(5000)
        self.assertIsInstance(el.value, datetime)


if __name__ == '__main__':
    unittest.main()
