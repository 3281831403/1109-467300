"""
Tests for the magnetic track review module.

Created on 6 Dec 2026

:author: semuadmin (Steve Smith)
"""

import unittest

from pynmeagps import NMEAReader
from pynmeagps.magreview import (
    TrackSample,
    TrackView,
    angle_difference,
    angular_interval,
    closed_interval,
    detent_grid,
    detent_indices,
    detent_values,
    feasible_shifts,
    magnetic_from_reading,
    normalize_angle,
    review_magnetic_tracks,
    review_rmc_vtg,
    shortest_angle,
    shortest_turn,
    signed_variation,
    solve_detents,
    true_track,
    true_turn,
    turn_within_limit,
    views_from_message,
)


class MagReviewTest(unittest.TestCase):
    """Magnetic review tests."""

    def setUp(self):
        self.maxDiff = None

    def tearDown(self):
        pass

    # *********************************************
    # Angular arithmetic
    # *********************************************

    def testNormalizeAngle(self):
        self.assertEqual(normalize_angle(360), 0.0)
        self.assertEqual(normalize_angle(-10), 350.0)
        self.assertEqual(normalize_angle(359.95), 359.95)

    def testAngleDifferenceNorth(self):
        self.assertEqual(angle_difference("359.95", "0.05"), 0.1)
        self.assertEqual(angle_difference("0.05", "359.95"), -0.1)
        self.assertEqual(shortest_angle("359.95", "0.05"), 0.1)

    def testShortestTurn(self):
        self.assertEqual(shortest_turn("359.95", "0.05"), 0.1)
        self.assertEqual(shortest_turn("0.05", "359.95"), 0.1)
        self.assertEqual(shortest_turn(10, 370), 0.0)

    def testTrueTrack(self):
        self.assertEqual(true_track("359.95", "0.05"), 0.0)
        self.assertEqual(true_track("359.95", "-0.05"), 359.9)
        self.assertEqual(true_track(10, 5), 15.0)

    def testTrueTurnSameVariation(self):
        # Same band, same variation: the 0.10 turn survives the wrap.
        self.assertEqual(true_turn("359.95", "0.05", "0.1", "0.1"), 0.1)

    def testTurnWithinLimitClosed(self):
        self.assertTrue(turn_within_limit("359.95", "0.05", "0.10"))
        self.assertFalse(turn_within_limit("359.95", "0.05", "0.09"))

    def testTurnWithinLimitNegative(self):
        with self.assertRaises(ValueError):
            turn_within_limit("359.95", "0.05", "-0.01")

    # *********************************************
    # Detents
    # *********************************************

    def testDetentIndices(self):
        self.assertEqual(detent_indices(1, 2, 1, 5), (0, 1, 2))
        self.assertEqual(detent_indices("0.1", "0.2", "9.9", "10.1"), (49, 50))

    def testDetentValues(self):
        self.assertEqual(
            detent_values("0.1", "0.2", "9.9", "10.1"), (9.9, 10.1)
        )
        self.assertEqual(detent_grid("0.1", "0.2", "9.9", "10.1"), (9.9, 10.1))

    def testDetentBoundariesInclusive(self):
        self.assertEqual(detent_values("0.1", "0.2", "9.9", "9.9"), (9.9,))
        self.assertEqual(detent_values("0.1", "0.2", "10.1", "10.1"), (10.1,))

    def testNarrowIntervalHasNoDetent(self):
        # Continuous value 10.0 exists, but the nearest grid values 9.9
        # and 10.1 are outside [9.91, 10.09].
        res = solve_detents("0.1", "0.2", "9.91", "10.09")
        self.assertEqual(res.continuous, 10.0)
        self.assertTrue(res.no_detent)
        self.assertEqual(res.detents, ())

    def testWideIntervalHasBothDetents(self):
        res = solve_detents("0.1", "0.2", "9.9", "10.1")
        self.assertEqual(res.values, (9.9, 10.1))
        self.assertFalse(res.no_detent)

    def testBadDetentStep(self):
        with self.assertRaises(ValueError):
            detent_values("0.1", "0", "9.9", "10.1")

    def testDetentLimit(self):
        with self.assertRaises(ValueError):
            detent_values(0, 0.1, 0, 100, limit=10)

    def testDetentOnGrid(self):
        grid = solve_detents("0.1", "0.2", "9.9", "10.1").interval
        self.assertTrue(grid.contains("10.0"))

    # *********************************************
    # Shift approval
    # *********************************************

    def testShiftTwoDegrees(self):
        first = detent_values("0.1", "0.2", "9.9", "10.1")
        second = detent_values("0.1", "0.2", "11.9", "12.1")
        pairs = feasible_shifts(first, second, "2")
        self.assertIn((9.9, 11.9, 2.0), [pair.as_tuple for pair in pairs])
        self.assertEqual(len(pairs), 3)

    def testShiftHalfDegreeFails(self):
        first = detent_values("0.1", "0.2", "9.9", "10.1")
        second = detent_values("0.1", "0.2", "11.9", "12.1")
        self.assertEqual(feasible_shifts(first, second, "0.5"), ())

    def testShiftNegativeLimit(self):
        with self.assertRaises(ValueError):
            feasible_shifts((1,), (2,), "-1")

    # *********************************************
    # Closed intervals
    # *********************************************

    def testClosedInterval(self):
        interval = closed_interval(9.9, 10.1)
        self.assertEqual(interval.as_tuple(), (9.9, 10.1))
        self.assertEqual(interval.width, 0.2)
        self.assertEqual(interval.midpoint, 10.0)
        self.assertTrue(interval.contains(9.9))
        self.assertTrue(interval.contains(10.1))
        self.assertFalse(interval.contains(10.2))

    def testClosedIntervalBadOrder(self):
        with self.assertRaises(ValueError):
            closed_interval(10.1, 9.9)

    def testClosedIntervalIntersection(self):
        self.assertEqual(
            closed_interval(0, 2).intersect(closed_interval(1, 3)).as_tuple(),
            (1.0, 2.0),
        )
        self.assertIsNone(closed_interval(0, 1).intersect(closed_interval(2, 3)))

    def testAngularIntervalWrap(self):
        interval = angular_interval("359.95", "0.05")
        self.assertTrue(interval.wraps)
        self.assertEqual(interval.width, 0.1)
        self.assertTrue(interval.contains("359.95"))
        self.assertTrue(interval.contains("0.0"))
        self.assertTrue(interval.contains("0.05"))
        self.assertFalse(interval.contains("0.06"))

    def testAngularIntervalPlain(self):
        interval = angular_interval(9, 11)
        self.assertFalse(interval.wraps)
        self.assertEqual(interval.width, 2.0)
        self.assertTrue(interval.contains(10))

    def testAngularIntervalIntersections(self):
        first = angular_interval(350, 10)
        second = angular_interval(355, 5)
        result = first.intersections(second)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].as_tuple(), (355.0, 5.0))

    def testAngularIntervalNoIntersection(self):
        self.assertEqual(
            angular_interval(0, 10).intersections(angular_interval(20, 30)),
            (),
        )

    # *********************************************
    # NMEA views
    # *********************************************

    def testSignedVariation(self):
        self.assertEqual(signed_variation("4.5", "W"), -4.5)
        self.assertEqual(signed_variation("4.5", "E"), 4.5)
        self.assertEqual(signed_variation("4.5"), 4.5)
        self.assertIsNone(signed_variation("", "E"))
        self.assertIsNone(signed_variation(None, "E"))
        with self.assertRaises(ValueError):
            signed_variation("4.5", "N")

    def testViewsFromRMC(self):
        msg = NMEAReader.parse(
            "$GNRMC,103607.00,A,5327.03942,N,00214.42462,W,0.046,359.95,"
            "060321,4.5,W,,A,V*46"
        )
        views = views_from_message(msg)
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0].field, "cog")
        self.assertEqual(views[0].true_track, 359.95)
        self.assertEqual(views[0].variation, -4.5)
        self.assertEqual(views[0].magnetic_track, 4.45)

    def testViewsFromVTG(self):
        msg = NMEAReader.parse(
            "$GNVTG,359.95,T,0.05,M,0.046,N,0.085,K,A*34"
        )
        views = views_from_message(msg)
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0].field, "cogm")
        self.assertEqual(views[0].magnetic_track, 0.05)
        self.assertEqual(views[0].true_track, 359.95)


    def testViewsFromRMCHAndVTGH(self):
        rmc = NMEAReader.parse(
            "$GNRMCH,103607.00,A,5327.03942,N,00214.42462,W,0.046,359.95,"
            "060321,,,A,V*5A"
        )
        vtg = NMEAReader.parse("$GNVTGH,359.95,T,0.05,M,0.046,N,0.085,K,A*7C")
        self.assertEqual(views_from_message(rmc)[0].true_track, 359.95)
        self.assertEqual(views_from_message(vtg)[0].magnetic_track, 0.05)

    def testFullCircleInterval(self):
        interval = angular_interval(0, 360)
        self.assertEqual(interval.width, 360.0)
        self.assertTrue(interval.contains(180))
        self.assertTrue(interval.contains(0))

    def testOnlyOneBandChange(self):
        report = review_magnetic_tracks(
            (
                {"band": "A", "magnetic_track": "10"},
                {"band": "B", "magnetic_track": "12"},
                {"band": "C", "magnetic_track": "12"},
            ),
            {"A": ("0.1", "0.2"), "B": ("0.1", "0.2"), "C": ("0.1", "0.2")},
            shift_limit="2",
            shift_positions=(1, 2),
            variation_intervals={
                "A": ("9.9", "10.1"),
                "B": ("11.9", "12.1"),
                "C": ("11.9", "12.1"),
            },
        )
        self.assertFalse(report.closable)
        self.assertEqual(len(report.shifts), 2)
        self.assertTrue(report.shifts[0].allowed)
        self.assertFalse(report.shifts[1].allowed)
        self.assertIn("exceeds one approved change", report.shifts[1].note)

    def testViewsFromOtherMessage(self):
        msg = NMEAReader.parse("$GNGLL,5327.04319,S,00214.41396,E,223232.00,A,A*68")
        self.assertEqual(views_from_message(msg), [])

    def testBlankVariationStaysNone(self):
        msg = NMEAReader.parse(
            "$GNRMC,103607.00,A,5327.03942,N,00214.42462,W,0.046,359.95,"
            "060321,,,A,V*12"
        )
        view = views_from_message(msg)[0]
        self.assertEqual(view.true_track, 359.95)
        self.assertIsNone(view.variation)
        self.assertIsNone(view.magnetic_track)

    def testMagneticFromReadingBadMsg(self):
        with self.assertRaises(ValueError):
            magnetic_from_reading("GGA", {})

    def testSameSampleViewsAgree(self):
        sample = TrackSample.from_views(
            0,
            "A",
            (TrackView("RMC", "cog", 0.05), TrackView("VTG", "cogm", 0.05)),
        )
        self.assertEqual(sample.magnetic_track, 0.05)

    def testSameSampleViewsDisagree(self):
        with self.assertRaises(ValueError):
            TrackSample.from_views(
                0,
                "A",
                (TrackView("RMC", "cog", 0.05), TrackView("VTG", "cogm", 0.15)),
            )

    def testSameSampleViewsAcrossNorthAgree(self):
        # 359.75 and -0.25 are the same angle on the circle.
        sample = TrackSample.from_views(
            0,
            "A",
            (TrackView("RMC", "cog", 359.75), TrackView("VTG", "cogm", -0.25)),
        )
        self.assertEqual(sample.magnetic_track, 359.75)

    # *********************************************
    # Full review
    # *********************************************

    def testReviewSameBandNorthTurnPasses(self):
        report = review_magnetic_tracks(
            ("359.95", "0.05"),
            {"A": ("0", "0.1")},
            true_interval=("359.95", "0.05"),
            turn_limit="0.10",
        )
        self.assertTrue(report.closable)
        self.assertEqual(report.bands["A"].detents, (0.0,))
        self.assertEqual(report.turns[0].turn, 0.1)
        self.assertTrue(report.turns[0].passed)
        self.assertEqual(report.samples[1].turn, 0.1)

    def testReviewSameBandNorthTurnFails(self):
        report = review_magnetic_tracks(
            ("359.95", "0.05"),
            {"A": ("0", "0.1")},
            true_interval=("359.95", "0.05"),
            turn_limit="0.09",
        )
        self.assertFalse(report.closable)
        self.assertIn("true turn 0.1 exceeds 0.09", report.failures[0])

    def testReviewNoDetentNarrow(self):
        report = review_magnetic_tracks(
            ("10",),
            {"A": ("0.1", "0.2")},
            variation_intervals={"A": ("9.91", "10.09")},
        )
        self.assertFalse(report.closable)
        self.assertEqual(report.no_detent_bands, ("A",))
        self.assertEqual(report.bands["A"].detents, ())
        self.assertIn("no usable detent", report.failures[0])

    def testReviewDetentWide(self):
        report = review_magnetic_tracks(
            ("10",),
            {"A": ("0.1", "0.2")},
            variation_intervals={"A": ("9.9", "10.1")},
        )
        self.assertTrue(report.closable)
        self.assertEqual(report.bands["A"].detents, (9.9, 10.1))

    def testReviewTwoBandsShiftApproved(self):
        report = review_magnetic_tracks(
            (
                {"band": "A", "magnetic_track": "10"},
                {"band": "B", "magnetic_track": "12"},
            ),
            {"A": ("0.1", "0.2"), "B": ("0.1", "0.2")},
            shift_limit="2",
            shift_positions=(1,),
            variation_intervals={"A": ("9.9", "10.1"), "B": ("11.9", "12.1")},
        )
        self.assertTrue(report.closable)
        self.assertEqual(len(report.shifts), 1)
        self.assertIn(
            (9.9, 11.9, 2.0),
            [pair.as_tuple for pair in report.shifts[0].pairs],
        )

    def testReviewTwoBandsShiftHalfFails(self):
        report = review_magnetic_tracks(
            (
                {"band": "A", "magnetic_track": "10"},
                {"band": "B", "magnetic_track": "12"},
            ),
            {"A": ("0.1", "0.2"), "B": ("0.1", "0.2")},
            shift_limit="0.5",
            shift_positions=(1,),
            variation_intervals={"A": ("9.9", "10.1"), "B": ("11.9", "12.1")},
        )
        self.assertFalse(report.closable)
        self.assertEqual(
            report.shifts[0].note, "no detent pair within approved shift"
        )

    def testReviewShiftNotApproved(self):
        report = review_magnetic_tracks(
            (
                {"band": "A", "magnetic_track": "10"},
                {"band": "B", "magnetic_track": "12"},
            ),
            {"A": ("0.1", "0.2"), "B": ("0.1", "0.2")},
            shift_limit="2",
            variation_intervals={"A": ("9.9", "10.1"), "B": ("11.9", "12.1")},
        )
        self.assertFalse(report.closable)
        self.assertIn("not approved", report.shifts[0].note)

    def testReviewResetSkipsPair(self):
        report = review_magnetic_tracks(
            ("359.95", "0.05", "0.15"),
            {"A": ("0", "0.1")},
            true_interval=("359.95", "0.25"),
            turn_limit="0.09",
            reset_positions=(2,),
        )
        self.assertFalse(report.closable)
        self.assertTrue(report.turns[1].skipped)
        self.assertEqual(report.turns[1].turn, None)

    def testReviewBlankTrackStaysNone(self):
        report = review_magnetic_tracks(
            ("359.95", ""),
            {"A": ("0", "0.1")},
            true_interval=("359.9", "0.2"),
            turn_limit="0.1",
        )
        self.assertFalse(report.closable)
        self.assertIsNone(report.samples[1].magnetic_track)
        self.assertEqual(report.samples[1].readings, ())
        self.assertIn("blank magnetic track", report.failures[0])

    def testReviewBlankReadingView(self):
        msg = NMEAReader.parse(
            "$GNRMC,103607.00,A,5327.03942,N,00214.42462,W,0.046,,060321,,,A,V*0F"
        )
        report = review_rmc_vtg(
            (msg,),
            bands={"A": ("0", "0.1")},
            true_interval=("0", "360"),
            band="A",
        )
        self.assertFalse(report.closable)
        self.assertEqual(report.samples[0].readings[0].value, None)

    def testReviewRMCVTGPair(self):
        rmc = NMEAReader.parse(
            "$GNRMC,103607.00,A,5327.03942,N,00214.42462,W,0.046,359.95,"
            "060321,,,A,V*12"
        )
        vtg = NMEAReader.parse("$GNVTG,359.95,T,0.05,M,0.046,N,0.085,K,A*34")
        report = review_rmc_vtg(
            (rmc,),
            (vtg,),
            bands={"A": ("0", "0.1")},
            true_interval=("359.9", "0.1"),
            turn_limit="0.1",
            band="A",
        )
        self.assertTrue(report.closable)
        self.assertEqual(len(report.samples[0].readings), 2)

    def testReviewMappingVariationStillCheckedAgainstTrue(self):
        report = review_magnetic_tracks(
            ("10",),
            {"A": ("0.1", "0.2")},
            true_interval=(0, 5),
            variation_intervals={"A": ("9.9", "10.1")},
        )
        self.assertFalse(report.closable)

    def testReviewUnknownBand(self):
        with self.assertRaises(ValueError):
            review_magnetic_tracks(
                ({"band": "Z", "magnetic_track": "10"},),
                {"A": ("0", "1")},
            )

    def testReviewNoSamples(self):
        with self.assertRaises(ValueError):
            review_magnetic_tracks((), {"A": ("0", "1")})

    def testReviewShiftPositionOutOfRange(self):
        with self.assertRaises(ValueError):
            review_magnetic_tracks(
                ("1", "2"),
                {"A": ("0", "1")},
                shift_positions=(5,),
            )

    def testReportToDict(self):
        report = review_magnetic_tracks(
            ("359.95", "0.05"),
            {"A": ("0", "0.1")},
            true_interval=("359.95", "0.05"),
            turn_limit="0.10",
        )
        data = report.to_dict()
        self.assertTrue(data["closable"])
        self.assertEqual(data["turns"][0]["turn"], 0.1)
        self.assertEqual(data["bands"]["A"]["detents"], [0.0])

    def testReportNoDetentSegments(self):
        report = review_magnetic_tracks(
            ("10",),
            {"A": ("0.1", "0.2")},
            variation_intervals={"A": ("9.91", "10.09")},
        )
        self.assertEqual(report.no_detent_segments, ("A",))


if __name__ == "__main__":
    unittest.main()
