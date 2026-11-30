"""Unit tests for the quote-request planning module."""

__copyright__ = "Copyright (C) 2026  Martin Blais"
__license__ = "GNU GPLv2"

import datetime
import itertools
import random
import unittest
from decimal import Decimal

from beancount import loader
from beancount.ops import quote_requests as qr
from beancount.utils import test_utils

D = datetime.date
PAIR_A = ("A", "USD")
PAIR_B = ("B", "USD")


def build_channels(blacklist_a_day2=False):
    blacklist = frozenset([(D(2024, 1, 2), PAIR_A)]) if blacklist_a_day2 else frozenset()
    vendor_v = qr.VendorChannel.batch(
        "VendorV",
        "V",
        Decimal("5"),
        3,
        [PAIR_A, PAIR_B],
        blacklist=blacklist,
    )
    vendor_s = qr.VendorChannel.single("VendorS", "S", Decimal("2"), [PAIR_A, PAIR_B])
    return [vendor_v, vendor_s]


def narrative_gaps():
    # A/USD is required on the 1st..3rd but already booked on the 2nd.
    # B/USD is missing on the 2nd only.
    return [
        (D(2024, 1, 1), "A", "USD"),
        (D(2024, 1, 3), "A", "USD"),
        (D(2024, 1, 2), "B", "USD"),
    ]


class TestNarrative(test_utils.TestCase):
    def test_batch_wins(self):
        plan = qr.solve_requests(build_channels(), narrative_gaps())
        self.assertEqual(Decimal("5"), plan.total_cost)
        self.assertEqual(1, len(plan.requests))
        request = plan.requests[0]
        self.assertEqual("VendorV", request.vendor)
        self.assertEqual(D(2024, 1, 1), request.start)
        self.assertEqual(D(2024, 1, 3), request.end)
        self.assertEqual(frozenset([PAIR_A, PAIR_B]), request.pairs)
        self.assertEqual(
            frozenset(narrative_gaps()),
            request.covers,
        )
        self.assertEqual((), plan.uncovered)
        self.assertEqual({gap: request for gap in narrative_gaps()}, plan.coverage)

    def test_blacklisted_combination_forces_singles(self):
        plan = qr.solve_requests(build_channels(blacklist_a_day2=True), narrative_gaps())
        # Three single-item requests at 2 each beats any legal V combination.
        self.assertEqual(Decimal("6"), plan.total_cost)
        self.assertEqual(
            ["VendorS", "VendorS", "VendorS"],
            [request.vendor for request in plan.requests],
        )
        self.assertEqual((), plan.uncovered)

        # No legal V request may list A/USD over a span including Jan 2nd,
        # even though the ledger already carries that internal price.
        candidates = qr.enumerate_requests(
            build_channels(blacklist_a_day2=True)[:1], narrative_gaps()
        )
        for request in candidates:
            if PAIR_A in request.pairs:
                self.assertFalse(request.start <= D(2024, 1, 2) <= request.end)

    def test_blacklist_checks_non_gap_days(self):
        # Jan 2nd A/USD is booked (not a gap) but blacklisted: the full-span
        # batch request must still be rejected rather than silently filtered.
        channels = build_channels(blacklist_a_day2=True)
        candidates = {
            (request.start, request.end, frozenset(request.pairs))
            for request in qr.enumerate_requests(channels[:1], narrative_gaps())
        }
        self.assertNotIn(
            (D(2024, 1, 1), D(2024, 1, 3), frozenset([PAIR_A, PAIR_B])),
            candidates,
        )
        self.assertNotIn(
            (D(2024, 1, 1), D(2024, 1, 3), frozenset([PAIR_A])),
            candidates,
        )


class TestChannelRestrictions(test_utils.TestCase):
    def test_closed_date_splits_batch_spans(self):
        channel = qr.VendorChannel.batch(
            "VendorV",
            "V",
            Decimal("5"),
            3,
            [PAIR_A],
            closed_dates=frozenset([D(2024, 1, 2)]),
        )
        gaps = [
            (D(2024, 1, 1), "A", "USD"),
            (D(2024, 1, 3), "A", "USD"),
        ]
        candidates = qr.enumerate_requests([channel], gaps)
        for request in candidates:
            self.assertFalse(request.start <= D(2024, 1, 2) <= request.end)
        # Two requests at 5 vs. two singles at 2 each: singles win.
        single = qr.VendorChannel.single("VendorS", "S", Decimal("2"), [PAIR_A])
        plan = qr.solve_requests([channel, single], gaps)
        self.assertEqual(Decimal("4"), plan.total_cost)
        self.assertEqual(
            ["VendorS", "VendorS"],
            [request.vendor for request in plan.requests],
        )

    def test_window_is_inclusive_at_both_ends(self):
        channel = qr.VendorChannel.single(
            "VendorS",
            "S",
            Decimal("2"),
            [PAIR_A],
            window_start=D(2024, 1, 2),
            window_end=D(2024, 1, 2),
        )
        gaps = [
            (D(2024, 1, 1), "A", "USD"),
            (D(2024, 1, 2), "A", "USD"),
            (D(2024, 1, 3), "A", "USD"),
        ]
        plan = qr.solve_requests([channel], gaps)
        self.assertEqual(Decimal("2"), plan.total_cost)
        self.assertEqual(
            [(D(2024, 1, 2), "A", "USD")],
            sorted(plan.coverage),
        )
        self.assertEqual(
            (
                (D(2024, 1, 1), "A", "USD"),
                (D(2024, 1, 3), "A", "USD"),
            ),
            plan.uncovered,
        )

    def test_pair_not_accepted(self):
        channel = qr.VendorChannel.single("VendorS", "S", Decimal("2"), [PAIR_A])
        gaps = [(D(2024, 1, 1), "B", "USD")]
        plan = qr.solve_requests([channel], gaps)
        self.assertEqual(Decimal("0"), plan.total_cost)
        self.assertEqual((), tuple(plan.requests))
        self.assertEqual(((D(2024, 1, 1), "B", "USD"),), plan.uncovered)

    def test_equal_cost_prefers_vendor_order(self):
        # Both channels cover the single gap at the same fee; the first listed
        # vendor must win.
        first = qr.VendorChannel.single("FirstVendor", "X", Decimal("2"), [PAIR_A])
        second = qr.VendorChannel.single("SecondVendor", "Y", Decimal("2"), [PAIR_A])
        gaps = [(D(2024, 1, 1), "A", "USD")]
        plan = qr.solve_requests([first, second], gaps)
        self.assertEqual(1, len(plan.requests))
        self.assertEqual("FirstVendor", plan.requests[0].vendor)

        plan_reversed = qr.solve_requests([second, first], gaps)
        self.assertEqual("SecondVendor", plan_reversed.requests[0].vendor)


class TestLedgerIntegration(test_utils.TestCase):
    @loader.load_doc()
    def test_gaps_from_holdings_across_month_boundary(self, entries, errors, _):
        """
        2024-01-01 open Assets:Invest:AAPL    AAPL
        2024-01-01 open Assets:Invest:Cash    USD
        2024-01-01 open Income:PnL

        2024-01-31 * "Buy across the month boundary"
          Assets:Invest:AAPL     10 AAPL {100.00 USD}
          Assets:Invest:Cash

        2024-02-01 price AAPL 101.00 USD

        2024-02-02 * "Sell"
          Assets:Invest:AAPL    -10 AAPL {100.00 USD}
          Assets:Invest:Cash   1050.00 USD
          Income:PnL
        """
        self.assertFalse(errors)
        gaps = qr.find_price_gaps(entries, D(2024, 2, 2))
        # Required on Jan 31st, Feb 1st and Feb 2nd; Feb 1st is booked.
        self.assertEqual(
            [
                (D(2024, 1, 31), "AAPL", "USD"),
                (D(2024, 2, 2), "AAPL", "USD"),
            ],
            gaps,
        )

        channel = qr.VendorChannel.single("VendorS", "S", Decimal("2"), [("AAPL", "USD")])
        plan = qr.solve_requests([channel], gaps)
        self.assertEqual(Decimal("4"), plan.total_cost)
        self.assertEqual(2, len(plan.requests))
        self.assertEqual((), plan.uncovered)
        for gap in gaps:
            self.assertEqual("VendorS", plan.coverage[gap].vendor)


class TestSolverOptimality(test_utils.TestCase):
    def _brute_force_cost(self, channels, gaps):
        requests = qr.enumerate_requests(channels, gaps)
        vendor_order = []
        for channel in channels:
            if channel.vendor not in vendor_order:
                vendor_order.append(channel.vendor)

        # Keep one request per distinct coverage set, like the solver does.
        distinct = {}
        for request in requests:
            mask = frozenset(request.covers)
            incumbent = distinct.get(mask)
            if incumbent is None or (request.fee, vendor_order.index(request.vendor)) < (
                incumbent.fee,
                vendor_order.index(incumbent.vendor),
            ):
                distinct[mask] = request
        candidates = list(distinct.values())
        # Like the solver, only the union-coverable subset must be covered.
        coverable = frozenset(
            itertools.chain.from_iterable(request.covers for request in candidates)
        )

        best = None
        for size in range(1, len(candidates) + 1):
            for subset in itertools.combinations(candidates, size):
                covered = frozenset(
                    itertools.chain.from_iterable(request.covers for request in subset)
                )
                if not coverable <= covered:
                    continue
                cost = sum((request.fee for request in subset), Decimal(0))
                counts = [0] * len(vendor_order)
                for request in subset:
                    counts[vendor_order.index(request.vendor)] += 1
                signature = (cost, tuple(-count for count in counts))
                if best is None or signature < best[0]:
                    best = (signature, cost)
        return best[1] if best is not None else Decimal("0")

    def test_random_small_instances(self):
        rng = random.Random(20261201)
        pairs = [("A", "USD"), ("B", "USD"), ("C", "USD")]
        dates = [D(2024, 1, 1) + datetime.timedelta(days=i) for i in range(5)]
        for _ in range(60):
            gaps = sorted(
                {(rng.choice(dates), *rng.choice(pairs)) for _ in range(rng.randint(1, 6))}
            )
            channels = []
            for index, vendor in enumerate(("VendorV", "VendorS", "VendorT")):
                if rng.random() >= 0.85:
                    continue
                accepted = frozenset(
                    pair for pair in pairs if rng.random() < 0.7
                ) or frozenset([pairs[0]])
                if index == 0:
                    channel = qr.VendorChannel.batch(
                        vendor,
                        "V",
                        Decimal(rng.randint(3, 7)),
                        rng.randint(2, 3),
                        accepted,
                        closed_dates=frozenset(
                            date for date in dates if rng.random() < 0.15
                        ),
                        blacklist=frozenset(
                            (date, pair)
                            for date in dates
                            for pair in accepted
                            if rng.random() < 0.1
                        ),
                    )
                else:
                    channel = qr.VendorChannel.single(
                        vendor,
                        "S",
                        Decimal(rng.randint(1, 4)),
                        accepted,
                    )
                channels.append(channel)

            plan = qr.solve_requests(channels, gaps)
            self.assertEqual(self._brute_force_cost(channels, gaps), plan.total_cost)
            covered = frozenset(
                itertools.chain.from_iterable(request.covers for request in plan.requests)
            )
            coverable = frozenset(gaps) - frozenset(plan.uncovered)
            self.assertEqual(coverable, covered & frozenset(gaps))
            for gap in coverable:
                self.assertIn(gap, plan.coverage)


class TestFormatting(test_utils.TestCase):
    def test_format_plan_lists_requests_and_coverage(self):
        plan = qr.solve_requests(build_channels(), narrative_gaps())
        text = qr.format_plan(plan)
        self.assertIn("Total cost: 5.00", text)
        self.assertIn("VendorV V batch 2024-01-01..2024-01-03", text)
        self.assertIn("2024-01-01 A/USD -> VendorV/V", text)
        self.assertIn("Uncovered:\n  (none)", text)

    def test_format_pair(self):
        self.assertEqual("A/USD", qr.format_pair(("A", "USD")))


if __name__ == "__main__":
    unittest.main()
