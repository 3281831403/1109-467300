"""
Unit Tests - Wind Report Calibration

The code is licensed under the MIT license.
"""

import unittest
from meteostat.windreport import (
    Sector,
    Instrument,
    daily_report,
    enumerate_reports,
    UNDETERMINED
)

# Sectors of the sample: northwest and northeast around north
SECTORS = [Sector('NW', 330, 360), Sector('NE', 0, 30),
           Sector('S', 30, 330)]


class TestSector(unittest.TestCase):

    """
    Sector class tests
    """

    def test_half_open_bounds(self):

        """
        Test: sector bounds are half-open [start, end)
        """

        northwest = Sector('NW', 330, 360)
        northeast = Sector('NE', 0, 30)

        self.assertTrue(northwest.contains(330))
        self.assertTrue(northwest.contains(359.9))
        self.assertFalse(northwest.contains(0))
        self.assertFalse(northwest.contains(329.9))
        self.assertTrue(northeast.contains(0))
        self.assertTrue(northeast.contains(29.9))
        self.assertFalse(northeast.contains(30))

    def test_wrapping_sector(self):

        """
        Test: sector wrapping across north
        """

        north = Sector('N', 350, 20)

        self.assertTrue(north.contains(355))
        self.assertTrue(north.contains(0))
        self.assertTrue(north.contains(19.9))
        self.assertFalse(north.contains(20))
        self.assertFalse(north.contains(340))

    def test_invalid_sector(self):

        """
        Test: invalid sector bounds are rejected
        """

        with self.assertRaises(ValueError):
            Sector('X', 10, 10)
        with self.assertRaises(ValueError):
            Sector('X', -5, 30)


class TestDailyReport(unittest.TestCase):

    """
    daily_report() tests
    """

    def test_calm_counts_as_used(self):

        """
        Test: zero speed is a valid calm record
        """

        instruments = [
            Instrument('A', 1, (0, 0), (90, 0), (None, 0))
        ]
        reports = daily_report(instruments, [0], SECTORS)

        self.assertEqual(reports[0]['used'], 1)
        self.assertEqual(reports[1]['used'], 1)
        self.assertEqual(reports[0]['sector'], UNDETERMINED)
        self.assertEqual(reports[1]['sector'], UNDETERMINED)

    def test_lost_direction_is_not_calm(self):

        """
        Test: positive speed without direction is dropped
        """

        instruments = [
            Instrument('A', 1, (0, 0), (None, 5), (None, 5)),
            Instrument('B', 1, (0, 0), (0, 3), (90, 3))
        ]
        reports = daily_report(instruments, [0, 0], SECTORS)

        self.assertEqual(reports[0]['used'], 1)
        self.assertEqual(reports[1]['used'], 1)
        self.assertEqual(reports[0]['sector'], 'NE')
        self.assertNotEqual(reports[1]['sector'], UNDETERMINED)

    def test_cancellation_has_no_direction(self):

        """
        Test: canceling instruments read as undetermined, not 0 degrees
        """

        instruments = [
            Instrument('A', 1, (0, 0), (0, 4), (10, 4)),
            Instrument('B', 1, (0, 0), (180, 4), (190, 4))
        ]
        reports = daily_report(instruments, [0, 0], SECTORS)

        for report in reports:
            self.assertEqual(report['sector'], UNDETERMINED)
            self.assertIsNone(report['direction'])
            self.assertEqual(report['used'], 2)

    def test_negative_speed_rejected(self):

        """
        Test: negative wind speed is rejected
        """

        with self.assertRaises(ValueError):
            Instrument('A', 1, (0, 0), (90, -1), (90, 1))


class TestEnumerateReports(unittest.TestCase):

    """
    enumerate_reports() tests
    """

    def setUp(self):

        # Sample: one instrument reads 350 and 10 degrees on two
        # days, positive speeds, correction from -15 to +15 degrees
        self.instruments = [
            Instrument('A', 1, (-15, 15), (350, 5), (10, 5))
        ]
        self.sectors = [Sector('NW', 330, 360), Sector('NE', 0, 30)]

    def test_simultaneous_pairings(self):

        """
        Test: only pairings sharing one correction angle can appear
        """

        combos = enumerate_reports(self.instruments, self.sectors)

        self.assertEqual(
            set(combos),
            {('NW', 'NW'), ('NW', 'NE'), ('NE', 'NE')})
        self.assertNotIn(('NE', 'NW'), combos)

    def test_calibration_tables(self):

        """
        Test: calibration tables hold two-day valid correction values
        """

        combos = enumerate_reports(self.instruments, self.sectors)

        table = lambda key: sorted(row['A'] for row in combos[key]['table'])

        self.assertEqual(table(('NW', 'NW')), [-15, -14, -13, -12, -11])
        self.assertEqual(table(('NW', 'NE')), list(range(-10, 10)))
        self.assertEqual(table(('NE', 'NE')), [10, 11, 12, 13, 14, 15])

        self.assertEqual(combos[('NW', 'NW')]['bounds']['A'], (-15, -11))
        self.assertEqual(combos[('NW', 'NE')]['bounds']['A'], (-10, 9))
        self.assertEqual(combos[('NE', 'NE')]['bounds']['A'], (10, 15))

    def test_used_pairs_reported(self):

        """
        Test: reports state how many pairs were actually used
        """

        instruments = self.instruments + [
            Instrument('B', 1, (0, 0), (None, 5), (270, 0))
        ]
        combos = enumerate_reports(instruments, self.sectors)

        for combo in combos.values():
            self.assertEqual(combo['used'], (1, 2))

    def test_undetermined_pairing(self):

        """
        Test: canceling instruments can read undetermined on both days
        """

        instruments = [
            Instrument('A', 2, (-5, 5), (0, 4), (10, 4)),
            Instrument('B', 2, (0, 0), (180, 4), (190, 4))
        ]
        combos = enumerate_reports(instruments, SECTORS)

        self.assertIn((UNDETERMINED, UNDETERMINED), combos)
        self.assertEqual(
            combos[(UNDETERMINED, UNDETERMINED)]['used'], (2, 2))

    def test_grid_guard(self):

        """
        Test: oversized grids are rejected
        """

        with self.assertRaises(ValueError):
            enumerate_reports(
                self.instruments, self.sectors, step=1e-6, max_grid=100)


if __name__ == '__main__':
    unittest.main()
