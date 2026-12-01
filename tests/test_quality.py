"""
Tests for the GNSS quality helpers.

Created on 2 Dec 2026
"""

import math
import random
import unittest

from pynmeagps import (
    Axis,
    GSTQuality,
    LocalAxes,
    NMEAMessage,
    NMEAReader,
    Precision,
    QualityError,
    QualityRecord,
    QualityStatus,
    QualityTable,
)

GST = "$GNGST,103607.00,38,60,38,89,15,24,31*63"


class QualityTest(unittest.TestCase):
    """Quality helper tests."""

    def setUp(self):
        self.maxDiff = None

    def test_parse_preserves_sentence(self):
        res = GSTQuality.from_sentence(GST)
        self.assertEqual(res.sentence, GST)
        self.assertEqual(res.identity, "GNGST")
        self.assertEqual(res.reported["std_major"], 60.0)
        self.assertEqual(res.reported["orient"], 89.0)
        self.assertEqual(res.precision_quantum, 1.0)

    def test_parse_from_message(self):
        msg = NMEAReader.parse(GST + "\r\n")
        res = GSTQuality.from_message(msg, rotation=30, source="rcv1")
        self.assertEqual(res.source, "rcv1")
        self.assertIn("$GNGST", res.sentence)

    def test_parse_from_gst_message_bytes(self):
        raw = (GST + "\r\n").encode("ascii")
        msg = NMEAReader.parse(raw)
        res = GSTQuality.from_message(msg, sentence=raw)
        self.assertEqual(res.sentence, GST)

    def test_rejects_non_gst(self):
        msg = NMEAReader.parse(
            "$GNGGA,103607.00,5327.03942,N,00214.42462,W,1,06,5.88,56.0,M,48.5,M,,*64"
        )
        with self.assertRaisesRegex(QualityError, "Expected a GST"):
            GSTQuality.from_message(msg)

    def test_bad_checksum(self):
        with self.assertRaises(Exception):
            GSTQuality.from_sentence("$GNGST,103607.00,38,60,38,89,15,24,31*00")

    def test_ellipse_covariance_east_north(self):
        res = GSTQuality.from_sentence(GST)
        east_var, north_var, cov = res.covariance
        # orient=89 => major axis almost due east
        self.assertAlmostEqual(math.sqrt(east_var), 59.9945, places=3)
        self.assertAlmostEqual(math.sqrt(north_var), 38.0086, places=3)
        self.assertGreater(cov, 0.0)

    def test_marginals_not_used_when_oriented(self):
        res = GSTQuality.from_sentence(GST)
        self.assertAlmostEqual(res.std_east, 59.9945, places=3)
        self.assertNotAlmostEqual(res.std_east, res.std_long)

    def test_standard_axes(self):
        res = GSTQuality.from_sentence(GST)
        self.assertTrue(res.axes.is_east_north)
        self.assertAlmostEqual(res.std_x, res.std_east)
        self.assertAlmostEqual(res.std_y, res.std_north)
        self.assertEqual(res.bounds_x[0], res.bounds_x[1])

    def test_rotated_axes_are_not_marginals(self):
        res = GSTQuality.from_sentence(GST, rotation=30)
        self.assertAlmostEqual(res.axes.x.azimuth, 120.0)
        self.assertAlmostEqual(res.axes.y.azimuth, 30.0)
        self.assertAlmostEqual(res.std_x, 55.0281, places=3)
        self.assertAlmostEqual(res.std_y, 44.8989, places=3)
        self.assertNotAlmostEqual(res.std_x, res.std_long)
        self.assertNotAlmostEqual(res.std_y, res.std_lat)

    def test_projection_invariant(self):
        # Rotating the target axes by 90 degrees swaps the two widths.
        a = GSTQuality.from_sentence(GST, rotation=0)
        b = GSTQuality.from_sentence(GST, rotation=90)
        self.assertAlmostEqual(a.std_x, b.std_y, places=9)
        self.assertAlmostEqual(a.std_y, b.std_x, places=9)

    def test_axes_from_matrix(self):
        axes = LocalAxes.from_matrix([[0.0, 1.0], [-1.0, 0.0]], x_name="x", y_name="y")
        self.assertAlmostEqual(axes.x.azimuth, 0.0)
        self.assertAlmostEqual(axes.y.azimuth, 270.0)
        res = GSTQuality.from_message(NMEAReader.parse(GST), axes=axes)
        self.assertTrue(math.isfinite(res.std_x))

    def test_axes_errors(self):
        with self.assertRaisesRegex(QualityError, "unit vector"):
            Axis("bad", 1.0, 1.0)
        with self.assertRaisesRegex(QualityError, "not orthogonal"):
            LocalAxes(Axis("a", 1.0, 0.0), Axis("b", 1.0, 0.0))
        with self.assertRaisesRegex(QualityError, "not orthogonal"):
            LocalAxes.from_azimuths(0, 45)
        with self.assertRaisesRegex(QualityError, "2x2"):
            LocalAxes.from_matrix([[1.0, 0.0]])

    def test_axes_accepts_reflection(self):
        axes = LocalAxes(Axis("x", 1.0, 0.0), Axis("y", 0.0, -1.0))
        self.assertFalse(axes.is_east_north)

    def test_local_covariance_correlation(self):
        res = GSTQuality.from_sentence(GST, rotation=30)
        x_var, y_var, xyc = res.local_covariance
        self.assertLessEqual(abs(xyc), math.sqrt(x_var * y_var) + 1e-9)

    def test_no_orient_diagonal(self):
        res = GSTQuality.from_sentence(
            "$GNGST,103607.00,38,20,10,,15,24,31*6C"
        )
        self.assertIsNone(res.orient)
        self.assertAlmostEqual(res.std_x, 24.0)
        self.assertAlmostEqual(res.std_y, 15.0)
        with self.assertRaisesRegex(QualityError, "without orient"):
            GSTQuality.from_sentence(
                "$GNGST,103607.00,38,20,10,,15,24,31*6C", rotation=30
            ).std_x

    def test_legacy_circular_does_not_need_orient(self):
        res = GSTQuality.from_sentence(
            "$GNGST,103607.00,38,10,10,,10,10,31*6D", rotation=30
        )
        self.assertAlmostEqual(res.std_x, 10.0)
        self.assertAlmostEqual(res.std_y, 10.0)

    def test_no_orientation_or_marginals(self):
        msg = NMEAMessage(
            "GN", "GST", 0, stdMajor=5.0, stdMinor=2.0, orient="", stdLat="", stdLong=""
        )
        with self.assertRaisesRegex(QualityError, "no orient"):
            GSTQuality.from_message(msg).covariance

    def test_missing_axes(self):
        msg = NMEAMessage(
            "GN",
            "GST",
            0,
            rangeRms="",
            stdMajor="",
            stdMinor="",
            orient="",
            stdLat="",
            stdLong="",
            stdAlt="",
        )
        with self.assertRaisesRegex(QualityError, "missing or invalid"):
            GSTQuality.from_message(msg)

    def test_as_dict(self):
        res = GSTQuality.from_sentence(GST, rotation=30, source="rcv")
        dic = res.as_dict()
        self.assertEqual(dic["sentence"], GST)
        self.assertEqual(dic["source"], "rcv")
        self.assertEqual(dic["precision"], 1.0)
        self.assertIn("reported", dic)
        self.assertEqual(dic["axes"]["x"]["azimuth"], 120.0)
        self.assertIn("bounds_x", dic["local"])

    def test_str(self):
        self.assertIn("GSTQuality", str(GSTQuality.from_sentence(GST)))

    def test_bad_sentence(self):
        with self.assertRaises(Exception):
            GSTQuality.from_sentence("$GNGST,1,2,3*00", validate=False)


class PrecisionTest(unittest.TestCase):
    """Precision quantum tests."""

    def test_interval(self):
        prec = Precision(0.01)
        self.assertEqual(prec.interval(1.0), (0.995, 1.005))
        self.assertTrue(prec.contains(1.0, 1.004))
        self.assertFalse(prec.contains(1.0, 1.02))

    def test_from_string(self):
        self.assertEqual(Precision.from_string("0.01").quantum, 0.01)
        self.assertEqual(Precision.from_string("1").quantum, 1.0)
        self.assertEqual(Precision.from_string("3e-2").quantum, 0.01)
        with self.assertRaisesRegex(QualityError, "empty"):
            Precision.from_string("")
        with self.assertRaisesRegex(QualityError, "Invalid"):
            Precision.from_string("x y")

    def test_invalid_quantum(self):
        with self.assertRaisesRegex(QualityError, "positive"):
            Precision(0.0)
        with self.assertRaisesRegex(QualityError, "positive"):
            Precision(-1.0)


class LegacyRecordTest(unittest.TestCase):
    """Legacy (no orient) rounded-record tests."""

    def setUp(self):
        # Truth: major 1.0, minor 0.4, azimuth 30 degrees.
        # East std = 0.6083, north std = 0.8888 -> rounded .01.
        self.rec = QualityRecord(
            "A", 1.0, 0.4, 0.89, 0.61, "$A", precision=Precision(0.01)
        )

    def test_ellipse_intervals_two_branches(self):
        ivs = self.rec.azimuth_intervals
        self.assertEqual(len(ivs), 2)
        self.assertTrue(any(iv[0] <= 30.0 <= iv[1] for iv in ivs))
        self.assertTrue(any(iv[0] <= 150.0 <= iv[1] for iv in ivs))

    def test_rounded_truth_inside_bands(self):
        for iv in self.rec.azimuth_intervals:
            for theta in (iv[0], sum(iv) / 2, iv[1]):
                elo, ehi, nlo, nhi = self.rec.bounds_east_north([iv])
                self.assertLessEqual(elo - 1e-9, 0.61)
                self.assertGreaterEqual(ehi + 1e-9, 0.61)
                self.assertLessEqual(nlo - 1e-9, 0.89)
                self.assertGreaterEqual(nhi + 1e-9, 0.89)

    def test_bounds_on_rotated_axis(self):
        lo, hi = self.rec.bounds_on_axis(120.0)
        self.assertLessEqual(lo, hi)
        # 120 degrees is broadside to the ~30 degree major axis.
        self.assertAlmostEqual(lo, 0.4, places=9)

    def test_axis_bounds_extrema(self):
        lo, hi = self.rec.bounds_on_axis(30.0)
        self.assertAlmostEqual(hi, 1.0, places=9)
        self.assertAlmostEqual(lo, 0.6027, places=3)

    def test_circular_record(self):
        rec = QualityRecord("C", 0.5, 0.5, 0.5, 0.5, "$C", precision=Precision(0.01))
        self.assertTrue(rec.is_circular)
        self.assertEqual(rec.azimuth_intervals, ((0.0, 180.0),))

    def test_inconsistent_record(self):
        rec = QualityRecord("D", 1.0, 0.2, 2.0, 2.0, "$D", precision=Precision(0.01))
        self.assertEqual(rec.azimuth_intervals, ())

    def test_from_sentence(self):
        sentence = "$GNGST,103607.00,38,1.0,0.4,,0.89,0.61,31*6E"
        rec = QualityRecord.from_sentence(sentence, source="legacy")
        self.assertEqual(rec.source, "legacy")
        self.assertEqual(rec.precision.quantum, 0.01)
        self.assertIsNone(rec.orient)

    def test_from_sentence_definite_orient(self):
        sentence = "$GNGST,103607.00,38,1.0,0.4,10.0,0.89,0.61,31*71"
        rec = QualityRecord.from_sentence(sentence, source="legacy")
        self.assertEqual(rec.orient, 10.0)
        self.assertEqual(rec.orient_precision, 0.1)

    def test_from_gst(self):
        gst = GSTQuality.from_sentence(GST, source="r1")
        rec = QualityRecord.from_gst(gst)
        self.assertEqual(rec.source, "r1")
        self.assertEqual(rec.sentence, GST)
        self.assertEqual(rec.std_major, 60.0)

    def test_from_gst_requires_marginals(self):
        msg = NMEAMessage(
            "GN", "GST", 0, stdMajor=1.0, stdMinor=0.4, stdLat="", stdLong=""
        )
        gst = GSTQuality.from_message(msg)
        with self.assertRaisesRegex(QualityError, "stdLat"):
            QualityRecord.from_gst(gst)

    def test_from_gst_requires_precision(self):
        msg = NMEAMessage(
            "GN", "GST", 0, stdMajor=1.0, stdMinor=0.4, stdLat=0.9, stdLong=0.6
        )
        gst = GSTQuality.from_message(msg)
        # A constructed message serialises its nominal values, so a quantum is
        # present; a caller can still explicitly remove it before adapting.
        object.__setattr__(gst, "precision", None)
        with self.assertRaisesRegex(QualityError, "precision"):
            QualityRecord.from_gst(gst)

    def test_record_validation(self):
        with self.assertRaisesRegex(QualityError, "source"):
            QualityRecord("", 1.0, 0.4, 0.9, 0.6)
        with self.assertRaisesRegex(QualityError, "greater than zero"):
            QualityRecord("A", -1.0, 0.4, 0.9, 0.6, precision=Precision(0.01))
        with self.assertRaisesRegex(QualityError, "Precision is required"):
            QualityRecord("A", 1.0, 0.4, 0.9, 0.6)

    def test_allowed_azimuth(self):
        rec = QualityRecord(
            "A",
            1.0,
            0.4,
            0.89,
            0.61,
            "$A",
            precision=Precision(0.01),
            allowed_azimuth=(20.0, 40.0),
        )
        # only the ~30 degree branch survives
        self.assertTrue(
            all(20.0 <= iv[0] and iv[1] <= 40.0 for iv in rec.azimuth_intervals)
        )

    def test_allowed_azimuth_crossing_north(self):
        rec = QualityRecord(
            "A",
            1.0,
            0.4,
            0.89,
            0.61,
            "$A",
            precision=Precision(0.01),
            allowed_azimuth=(340.0, 30.0),
        )
        self.assertTrue(rec.azimuth_intervals)
        self.assertTrue(
            all(
                (iv[0] >= 340.0 - 1e-9 or iv[1] <= 30.0 + 1e-9)
                for iv in rec.azimuth_intervals
            )
        )


class IntervalPropertyTest(unittest.TestCase):
    """Property checks for the exact interval solver."""

    def test_truth_is_always_admitted(self):
        rng = random.Random(7)
        for _ in range(1000):
            major = round(rng.uniform(0.2, 2.0), 2)
            minor = round(rng.uniform(0.05, major), 2)
            theta = rng.uniform(0.0, 180.0)
            d = major * major - minor * minor
            north = math.sqrt(
                minor * minor + d * math.cos(math.radians(theta)) ** 2
            )
            east = math.sqrt(minor * minor + d * math.sin(math.radians(theta)) ** 2)
            rec = QualityRecord(
                "A",
                major,
                minor,
                round(north, 2),
                round(east, 2),
                "$A",
                precision=Precision(0.01),
            )
            self.assertTrue(
                any(
                    low - 1e-9 <= theta % 180.0 <= high + 1e-9
                    for low, high in rec.azimuth_intervals
                ),
                msg=f"truth {theta} not in {rec.azimuth_intervals}",
            )

    def test_true_axis_width_inside_bounds(self):
        rng = random.Random(11)
        for _ in range(1000):
            major = round(rng.uniform(0.2, 2.0), 2)
            minor = round(rng.uniform(0.05, major), 2)
            theta = rng.uniform(0.0, 180.0)
            axis = rng.uniform(0.0, 360.0)
            d = major * major - minor * minor
            true = math.sqrt(
                minor * minor + d * math.cos(math.radians(theta - axis)) ** 2
            )
            rec = QualityRecord(
                "A",
                major,
                minor,
                round(
                    math.sqrt(
                        minor * minor + d * math.cos(math.radians(theta)) ** 2
                    ),
                    2,
                ),
                round(
                    math.sqrt(
                        minor * minor + d * math.sin(math.radians(theta)) ** 2
                    ),
                    2,
                ),
                "$A",
                precision=Precision(0.01),
            )
            low, high = rec.bounds_on_axis(axis)
            self.assertLessEqual(low - 1e-9, true)
            self.assertGreaterEqual(high + 1e-9, true)


class QualityTableTest(unittest.TestCase):
    """Joint orientation and table tests."""

    def setUp(self):
        self.a = QualityRecord(
            "A", 1.0, 0.5, 0.99, 0.52, "$A", base="mast", precision=Precision(0.01)
        )
        self.b = QualityRecord(
            "B",
            0.4,
            0.2,
            0.4,
            0.2,
            "$B",
            base="mast",
            orient=10.0,
            precision=Precision(0.01),
        )

    def test_two_branches_alone(self):
        table = QualityTable([self.a])
        self.assertEqual(len(table.base_intervals["mast"]), 2)
        self.assertTrue(table.feasible)

    def test_definite_record_narrows_shared_base(self):
        table = QualityTable([self.a, self.b], limit=0.6)
        ivs = table.base_intervals["mast"]
        self.assertEqual(len(ivs), 1)
        self.assertAlmostEqual(ivs[0][0], 10.0)
        self.assertAlmostEqual(ivs[0][1], 10.0)
        # A must now use only the ~10 degree branch.
        a_res = table.result("A")
        self.assertEqual(len(a_res.azimuth_intervals), 1)

    def test_later_record_changes_earlier_judgement(self):
        alone = QualityTable([self.a], limit=0.95)
        with_b = QualityTable([self.a, self.b], limit=0.95)
        alone_a = alone.result("A")
        later_a = with_b.result("A")
        self.assertGreater(alone_a.x_bounds[1], later_a.x_bounds[1])
        self.assertGreater(alone_a.y_bounds[1], later_a.y_bounds[1])

    def test_conflict_reports_sentences(self):
        b2 = QualityRecord(
            "B",
            0.4,
            0.2,
            0.4,
            0.2,
            "$B2",
            base="mast",
            orient=70.0,
            precision=Precision(0.01),
        )
        table = QualityTable([self.a, b2])
        self.assertFalse(table.feasible)
        self.assertEqual(table.conflicts, ("$A", "$B2"))
        self.assertEqual(table.result("A").status, QualityStatus.UNDETERMINED)
        self.assertTrue(table.result("A").conflict)

    def test_own_bases_do_not_couple(self):
        b_other = QualityRecord(
            "B",
            0.4,
            0.2,
            0.4,
            0.2,
            "$B",
            base="other",
            orient=70.0,
            precision=Precision(0.01),
        )
        table = QualityTable([self.a, b_other])
        self.assertTrue(table.feasible)
        self.assertEqual(len(table.base_intervals["mast"]), 2)

    def test_install_offset(self):
        # A's ~10 degree branch, with a 150 degree install offset, places the
        # shared base near 40 degrees (10 - 150 mod 180).
        a_shifted = QualityRecord(
            "A",
            1.0,
            0.5,
            0.99,
            0.52,
            "$A",
            base="mast",
            install_offset=150.0,
            precision=Precision(0.01),
        )
        b_at_40 = QualityRecord(
            "B",
            0.4,
            0.2,
            0.4,
            0.2,
            "$B",
            base="mast",
            orient=40.0,
            precision=Precision(0.01),
        )
        table = QualityTable([a_shifted, b_at_40])
        ivs = table.base_intervals["mast"]
        self.assertTrue(any(abs(low - 40.0) < 2.0 for low, _ in ivs))
        self.assertTrue(table.feasible)

    def test_install_offset_wraps(self):
        rec = QualityRecord(
            "A", 0.5, 0.5, 0.5, 0.5, "$A", base="mast",
            install_offset=170.0, precision=Precision(0.01),
        )
        table = QualityTable([rec])
        self.assertTrue(table.feasible)

    def test_local_axes_bounds(self):
        table = QualityTable(
            [self.a], axes=LocalAxes.rotated_from_east_north(30), limit=0.95
        )
        row = table.result("A")
        self.assertLess(row.x_bounds[0], row.x_bounds[1])
        self.assertLess(row.y_bounds[0], row.y_bounds[1])
        self.assertLess(row.east_bounds[0], row.north_bounds[1] + 1.0)

    def test_status_pass(self):
        table = QualityTable([self.a], limit=0.999)
        self.assertEqual(table.result("A").status, QualityStatus.PASS)

    def test_status_fail(self):
        table = QualityTable([self.a], limit=0.5)
        self.assertEqual(table.result("A").status, QualityStatus.FAIL)

    def test_status_undetermined(self):
        # One axis (x ~= 0.52) is within the limit and the other (y ~= 0.99)
        # straddles it, so neither PASS nor FAIL is justified.
        table = QualityTable([self.a], limit=0.99)
        self.assertEqual(table.result("A").status, QualityStatus.UNDETERMINED)
        self.assertIsNotNone(table.result("A").note)

    def test_no_limit(self):
        table = QualityTable([self.a])
        self.assertEqual(table.result("A").status, QualityStatus.UNDETERMINED)
        self.assertEqual(table.result("A").note, "no limit supplied")

    def test_as_rows_and_dict(self):
        table = QualityTable([self.a], axes=LocalAxes.rotated_from_east_north(30))
        rows = table.as_rows()
        self.assertEqual(rows[0]["source"], "A")
        self.assertEqual(rows[0]["sentence"], "$A")
        self.assertEqual(rows[0]["precision"], 0.01)
        self.assertIn("x_bounds", rows[0])
        self.assertIn("azimuth_intervals", rows[0])

    def test_unknown_record(self):
        table = QualityTable([self.a])
        with self.assertRaisesRegex(QualityError, "Unknown record"):
            table.result("missing")

    def test_empty_table(self):
        with self.assertRaisesRegex(QualityError, "at least one"):
            QualityTable([])

    def test_duplicate_sources(self):
        copy = QualityRecord(
            "A", 1.0, 0.5, 0.99, 0.52, "$A2", precision=Precision(0.01)
        )
        with self.assertRaisesRegex(QualityError, "Duplicate"):
            QualityTable([self.a, copy])

    def test_bad_axes_and_limit(self):
        with self.assertRaisesRegex(QualityError, "LocalAxes"):
            QualityTable([self.a], axes="east")
        with self.assertRaisesRegex(QualityError, "limit"):
            QualityTable([self.a], limit=-1.0)

    def test_inconsistent_record_row(self):
        bad = QualityRecord("X", 1.0, 0.2, 2.0, 2.0, "$X", precision=Precision(0.01))
        table = QualityTable([bad])
        row = table.result("X")
        self.assertEqual(row.status, QualityStatus.UNDETERMINED)
        self.assertIn("inconsistent", row.note)

    def test_conflicting_record_with_margin(self):
        # A base-relative interval at the seam must not produce a false conflict.
        rec = QualityRecord(
            "A",
            1.0,
            0.4,
            0.89,
            0.61,
            "$A",
            base="mast",
            install_offset=179.0,
            precision=Precision(0.01),
        )
        table = QualityTable([rec])
        self.assertTrue(table.feasible)
        self.assertIsNotNone(table.result("A").x_bounds)


if __name__ == "__main__":
    unittest.main()
