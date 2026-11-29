"""
Tests for :mod:`agate.psi`.
"""

from datetime import date
from decimal import Decimal
from tempfile import NamedTemporaryFile

from agate import Table, Text
from agate.data_types import Date, Number
from agate.psi import (
    BUCKETS,
    PsiBatchError,
    PsiReporter,
    RevisionConflictError,
)
from agate.testcase import AgateTestCase

REFERENCE_START = date(2026, 6, 1)
REFERENCE_END = date(2026, 6, 2)

COLUMN_NAMES = ['order_id', 'revision', 'operation', 'buyer_id', 'business_date', 'channel']


def make_table(rows):
    return Table(
        rows,
        COLUMN_NAMES,
        [
            Text(),
            Number(),
            Text(),
            Text(),
            Date(date_format='%Y-%m-%d'),
            Text(),
        ],
    )


def make_reporter():
    return PsiReporter(REFERENCE_START, REFERENCE_END)


def order(order_id, revision=1, buyer_id='u', business_date='2026-06-03', channel='A', operation='add'):
    return (order_id, revision, operation, buyer_id, business_date, channel)


def cancel(order_id, revision):
    return (order_id, revision, 'cancel', None, None, None)


def counts(report, side='daily'):
    values = report.daily_counts if side == 'daily' else report.reference_counts

    return tuple(values[bucket] for bucket in BUCKETS)


class TestPsiExample(AgateTestCase):
    def setUp(self):
        self.reporter = make_reporter()

        self.reporter.ingest(make_table([
            order('a1', 1, 'u', '2026-06-01', 'A'),
            order('a2', 1, 'u', '2026-06-02', 'B'),
            order('a3', 1, 'v', '2026-06-01', 'A'),
            order('a4', 1, 'w', '2026-06-02', 'C'),
        ]))
        self.reporter.ingest(make_table([
            order('x', 1, 'u', '2026-06-03', 'A'),
            order('y', 1, 'u', '2026-06-03', 'B'),
            order('k', 1, 't', '2026-06-04', 'B'),
        ]))

    def test_initial_reports(self):
        report = self.reporter.latest_report('2026-06-03')

        self.assertEqual(counts(report, 'reference'), (1, 0, 1, 0))
        self.assertEqual(counts(report, 'daily'), (0, 1, 0, 0))
        self.assertEqual(report.status, 'ok')

        report = self.reporter.latest_report('2026-06-04')

        self.assertEqual(counts(report, 'reference'), (1, 1, 1, 0))
        self.assertEqual(counts(report, 'daily'), (0, 1, 0, 0))

    def test_correct_date_and_channel(self):
        result = self.reporter.ingest(make_table([
            order('y', 2, 'u', '2026-06-02', 'A', operation='correct'),
        ]))

        self.assertEqual(result.changed_order_ids, ('y',))

        report = self.reporter.latest_report('2026-06-03')

        self.assertEqual(counts(report, 'daily'), (1, 0, 0, 0))
        self.assertEqual(counts(report, 'reference'), (1, 0, 1, 0))

        report = self.reporter.latest_report('2026-06-04')

        self.assertEqual(counts(report, 'reference'), (2, 0, 1, 0))
        self.assertEqual(counts(report, 'daily'), (0, 1, 0, 0))

    def test_reports_are_numbered_and_immutable(self):
        first = self.reporter.latest_report('2026-06-03')

        self.reporter.ingest(make_table([
            order('y', 2, 'u', '2026-06-02', 'A', operation='correct'),
        ]))

        latest = self.reporter.latest_report('2026-06-03')

        self.assertNotEqual(first.report_id, latest.report_id)
        self.assertEqual(self.reporter.get_report(first.report_id), first)
        self.assertEqual(counts(first, 'daily'), (0, 1, 0, 0))

    def test_save_and_load(self):
        with NamedTemporaryFile(suffix='.json') as file:
            self.reporter.save(file.name)
            loaded = PsiReporter.load(file.name)

        self.assertEqual(loaded.reference_counts, self.reporter.reference_counts)
        self.assertEqual(
            loaded.latest_report('2026-06-03'),
            self.reporter.latest_report('2026-06-03'),
        )

    def test_cancel_batch(self):
        self.reporter.ingest(make_table([
            order('y', 2, 'u', '2026-06-02', 'A', operation='correct'),
        ]))

        before = self.reporter.latest_report('2026-06-03')

        with NamedTemporaryFile(suffix='.json') as file:
            self.reporter.save(file.name)
            loaded = PsiReporter.load(file.name)

        result = loaded.ingest(make_table([
            cancel('x', 2),
            cancel('y', 3),
            order('y', 1, 'u', '2026-06-03', 'B'),
        ]))

        self.assertEqual(result.stale_rows, 1)

        report = loaded.latest_report('2026-06-03')

        self.assertEqual(counts(report, 'reference'), (1, 1, 1, 0))
        self.assertEqual(counts(report, 'daily'), (0, 0, 0, 0))
        self.assertEqual(report.status, 'no_data')
        self.assertIsNone(report.psi)
        self.assertIsNone(report.daily_proportions)
        self.assertIsNone(report.reference_proportions)

        report = loaded.latest_report('2026-06-04')

        self.assertEqual(counts(report, 'reference'), (1, 1, 1, 0))
        self.assertEqual(counts(report, 'daily'), (0, 1, 0, 0))

        self.assertEqual(loaded.get_report(before.report_id), before)


class TestPsiBatching(AgateTestCase):
    def test_row_order_does_not_matter(self):
        rows = [
            order('x', 1, 'u', '2026-06-03', 'A'),
            order('y', 1, 'u', '2026-06-03', 'B'),
            order('z', 2, 'u', '2026-06-03', 'B', operation='correct'),
            order('w', 1, 'v', '2026-06-03', 'A'),
        ]

        first = make_reporter()
        first.ingest(make_table(rows))

        second = make_reporter()
        second.ingest(make_table(reversed(rows)))

        self.assertEqual(
            first.latest_report('2026-06-03'),
            second.latest_report('2026-06-03'),
        )

    def test_same_batch_uses_highest_revision(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('x', 1, 'u', '2026-06-03', 'A'),
            order('x', 2, 'u', '2026-06-03', 'B', operation='correct'),
        ]))

        report = reporter.latest_report('2026-06-03')

        self.assertEqual(counts(report, 'daily'), (0, 1, 0, 0))
        self.assertEqual(reporter.orders['x'].revision, 2)

    def test_stale_revision_is_ignored(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('x', 2, 'u', '2026-06-03', 'B'),
        ]))

        result = reporter.ingest(make_table([
            order('x', 1, 'v', '2026-06-01', 'A'),
        ]))

        self.assertEqual(result.stale_rows, 1)
        self.assertEqual(result.changed_order_ids, ())
        self.assertEqual(reporter.orders['x'].buyer_id, 'u')
        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (0, 1, 0, 0))

    def test_duplicate_row_is_only_counted_once(self):
        reporter = make_reporter()

        result = reporter.ingest(make_table([
            order('x', 1, 'u', '2026-06-03', 'A'),
            order('x', 1, 'u', '2026-06-03', 'A'),
        ]))

        self.assertEqual(result.duplicate_rows, 1)
        self.assertEqual(len(result.changed_order_ids), 1)

        result = reporter.ingest(make_table([
            order('x', 1, 'u', '2026-06-03', 'A'),
        ]))

        self.assertEqual(result.duplicate_rows, 0)
        self.assertEqual(result.unchanged_rows, 1)
        self.assertEqual(result.changed_order_ids, ())

    def test_conflicting_same_revision_rejects_batch(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('x', 1, 'u', '2026-06-03', 'A'),
        ]))

        before = reporter.latest_report('2026-06-03')

        with self.assertRaises(RevisionConflictError) as context:
            reporter.ingest(make_table([
                order('y', 1, 'v', '2026-06-03', 'A'),
                order('x', 1, 'u', '2026-06-03', 'B', operation='correct'),
            ]))

        self.assertEqual(context.exception.order_id, 'x')
        self.assertEqual(context.exception.revision, 1)
        self.assertIn("'x'", str(context.exception))
        self.assertEqual(reporter.latest_report('2026-06-03'), before)
        self.assertNotIn('y', reporter.orders)

    def test_conflicting_rows_in_same_batch_reject_batch(self):
        reporter = make_reporter()

        with self.assertRaises(RevisionConflictError) as context:
            reporter.ingest(make_table([
                order('x', 1, 'u', '2026-06-03', 'A'),
                order('x', 1, 'u', '2026-06-03', 'B'),
            ]))

        self.assertEqual(context.exception.order_id, 'x')
        self.assertEqual(context.exception.revision, 1)
        self.assertEqual(reporter.orders, {})

    def test_duplicate_cancellation_is_accepted(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('x', 1, 'u', '2026-06-03', 'A'),
        ]))

        result = reporter.ingest(make_table([
            cancel('x', 2),
            cancel('x', 2),
        ]))

        self.assertEqual(result.duplicate_rows, 1)
        self.assertTrue(reporter.orders['x'].canceled)


class TestPsiChannelSelection(AgateTestCase):
    def test_last_order_by_text_order_id(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('2', 1, 'u', '2026-06-03', 'A'),
            order('10', 1, 'u', '2026-06-03', 'B'),
        ]))

        # Text order ids sort "2" after "10", so "2" wins over "10".
        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (1, 0, 0, 0))

    def test_reference_uses_last_order_across_reference_dates(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-02', 'A'),
            order('z', 1, 'u', '2026-06-01', 'B'),
        ]))

        self.assertEqual(reporter.reference_counts, {'A': 1, 'B': 0, 'other': 0, 'missing': 0})

    def test_unknown_and_missing_channels(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'C'),
            order('b', 1, 'v', '2026-06-03', None),
            order('c', 1, 'w', '2026-06-03', ''),
            order('d', 1, 't', '2026-06-03', 'A'),
        ]))

        self.assertEqual(
            counts(reporter.latest_report('2026-06-03'), 'daily'),
            (1, 0, 1, 2),
        )

    def test_buyer_on_report_date_is_excluded_from_reference_only_that_day(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-01', 'A'),
            order('b', 1, 'u', '2026-06-03', 'B'),
            order('c', 1, 'u', '2026-06-04', 'B'),
        ]))

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'reference'), (0, 0, 0, 0))
        self.assertEqual(counts(reporter.latest_report('2026-06-04'), 'reference'), (0, 0, 0, 0))

        reporter.ingest(make_table([
            cancel('c', 2),
        ]))

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'reference'), (0, 0, 0, 0))
        self.assertEqual(counts(reporter.latest_report('2026-06-04'), 'reference'), (1, 0, 0, 0))


class TestPsiMetrics(AgateTestCase):
    def setUp(self):
        self.reporter = make_reporter()

        self.reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-01', 'A'),
            order('b', 1, 'v', '2026-06-01', 'B'),
            order('c', 1, 'w', '2026-06-01', 'A'),
            order('d', 1, 'x', '2026-06-02', 'C'),
        ]))
        self.reporter.ingest(make_table([
            order('e', 1, 'u', '2026-06-03', 'A'),
            order('f', 1, 'v', '2026-06-03', 'B'),
        ]))
        self.report = self.reporter.latest_report('2026-06-03')

    def test_counts(self):
        self.assertEqual(counts(self.report, 'reference'), (1, 0, 1, 0))
        self.assertEqual(counts(self.report, 'daily'), (1, 1, 0, 0))

    def test_proportions_use_add_one_smoothing(self):
        expected = {
            'A': Decimal(2) / Decimal(6),
            'B': Decimal(2) / Decimal(6),
            'other': Decimal(1) / Decimal(6),
            'missing': Decimal(1) / Decimal(6),
        }

        self.assertEqual(self.report.daily_proportions, expected)

        expected_reference = {
            'A': Decimal(2) / Decimal(6),
            'B': Decimal(1) / Decimal(6),
            'other': Decimal(2) / Decimal(6),
            'missing': Decimal(1) / Decimal(6),
        }

        self.assertEqual(self.report.reference_proportions, expected_reference)

    def test_contributions_and_total(self):
        total = Decimal(0)

        for bucket in BUCKETS:
            daily = self.report.daily_proportions[bucket]
            reference = self.report.reference_proportions[bucket]
            expected = (daily - reference) * (daily / reference).ln()

            self.assertEqual(self.report.contributions[bucket], expected)
            total += expected

        self.assertEqual(self.report.psi, total)

    def test_no_data_leaves_metrics_empty(self):
        self.reporter.ingest(make_table([
            cancel('e', 2),
            cancel('f', 2),
        ]))

        report = self.reporter.latest_report('2026-06-03')

        self.assertEqual(report.status, 'no_data')
        self.assertEqual(report.status_label, '无数据')
        self.assertEqual(counts(report, 'daily'), (0, 0, 0, 0))
        self.assertEqual(counts(report, 'reference'), (2, 1, 1, 0))
        self.assertIsNone(report.daily_proportions)
        self.assertIsNone(report.reference_proportions)
        self.assertIsNone(report.contributions)
        self.assertIsNone(report.psi)

    def test_no_reference_data_leaves_metrics_empty(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
        ]))

        report = reporter.latest_report('2026-06-03')

        self.assertEqual(counts(report, 'daily'), (1, 0, 0, 0))
        self.assertEqual(counts(report, 'reference'), (0, 0, 0, 0))
        self.assertEqual(report.status, 'no_data')
        self.assertIsNone(report.psi)


class TestPsiValidation(AgateTestCase):
    def test_malformed_row_rejects_batch(self):
        reporter = make_reporter()

        with self.assertRaises(PsiBatchError):
            reporter.ingest(make_table([
                order('x', 0, 'u', '2026-06-03', 'A'),
            ]))

        self.assertEqual(reporter.orders, {})

    def test_unknown_operation_rejects_batch(self):
        reporter = make_reporter()

        with self.assertRaises(PsiBatchError):
            reporter.ingest(make_table([
                order('x', 1, 'u', '2026-06-03', 'A', operation='rename'),
            ]))

    def test_automatic_column_names(self):
        reporter = make_reporter()

        table = Table(
            [('x', 1, '新增', 'u', '2026-06-03', 'A')],
            ['订单号', '修订号', '操作', '买家号', '业务日期', '渠道'],
            [Text(), Number(), Text(), Text(), Date(date_format='%Y-%m-%d'), Text()],
        )

        reporter.ingest(table)

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (1, 0, 0, 0))

    def test_custom_column_names(self):
        reporter = PsiReporter(
            REFERENCE_START,
            REFERENCE_END,
            column_names={
                'order_id': 'id',
                'revision': 'rev',
                'operation': 'op',
                'buyer_id': 'buyer',
                'business_date': 'day',
                'channel': 'channel',
            },
        )

        reporter.ingest(Table(
            [('x', 1, 'add', 'u', '2026-06-03', 'A')],
            ['id', 'rev', 'op', 'buyer', 'day', 'channel'],
            [Text(), Number(), Text(), Text(), Date(date_format='%Y-%m-%d'), Text()],
        ))

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (1, 0, 0, 0))

    def test_accepts_plain_sequences_and_dicts(self):
        reporter = make_reporter()

        reporter.ingest([
            ('x', 1, 'add', 'u', '2026-06-03', 'A'),
            {
                'order_id': 'y',
                'revision': 1,
                'operation': 'add',
                'buyer_id': 'v',
                'business_date': '2026-06-03',
                'channel': 'B',
            },
        ])

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (1, 1, 0, 0))


class TestPsiIncrementalQueries(AgateTestCase):
    def test_reference_only_depends_on_report_date_buyers(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-01', 'A'),
            order('b', 1, 'v', '2026-06-01', 'B'),
            order('c', 1, 'w', '2026-06-02', 'A'),
        ]))
        reporter.ingest(make_table([
            order('d', 1, 'u', '2026-06-03', 'B'),
        ]))

        report = reporter.latest_report('2026-06-03')

        # v and w remain in the reference side because only u is on the report date.
        self.assertEqual(counts(report, 'reference'), (1, 1, 0, 0))

    def test_report_date_changes_update_both_dates(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
            order('b', 1, 'u', '2026-06-04', 'B'),
        ]))

        reporter.ingest(make_table([
            order('b', 2, 'u', '2026-06-03', 'B', operation='correct'),
        ]))

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (0, 1, 0, 0))
        self.assertEqual(counts(reporter.latest_report('2026-06-04'), 'daily'), (0, 0, 0, 0))


class TestPsiPublish(AgateTestCase):
    def test_publish_without_changes(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-01', 'A'),
        ]))

        report = reporter.publish('2026-06-03')

        self.assertIsNotNone(report)
        self.assertEqual(counts(report, 'daily'), (0, 0, 0, 0))
        self.assertEqual(report.status, 'no_data')
        self.assertIsNone(reporter.publish('2026-06-03'))

    def test_publish_rejects_reference_dates(self):
        reporter = make_reporter()

        with self.assertRaises(ValueError):
            reporter.publish('2026-06-02')

    def test_publish_then_ingest_updates_same_report_date(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-01', 'A'),
        ]))
        reporter.publish('2026-06-03')

        result = reporter.ingest(make_table([
            order('b', 1, 'u', '2026-06-03', 'B'),
        ]))

        self.assertEqual(len(result.published_reports), 1)
        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (0, 1, 0, 0))

    def test_metrics_accept_partial_counts(self):
        status, daily, reference, contributions, psi = PsiReporter._metrics(
            {'A': 2},
            {'B': 1},
        )

        self.assertEqual(status, 'ok')
        self.assertEqual(set(daily), set(BUCKETS))
        self.assertEqual(daily['A'], Decimal(3) / Decimal(6))
        self.assertEqual(daily['missing'], Decimal(1) / Decimal(6))
        self.assertIsNotNone(psi)


class TestPsiEdgeCases(AgateTestCase):
    def test_invalid_date_rejects_batch_with_row_context(self):
        reporter = make_reporter()

        with self.assertRaises(PsiBatchError) as context:
            reporter.ingest([
                ('x', 1, 'add', 'u', 'not-a-date', 'A'),
            ])

        self.assertEqual(context.exception.row_index, 0)

    def test_last_order_is_per_buyer(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
            order('b', 1, 'v', '2026-06-03', 'B'),
        ]))

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (1, 1, 0, 0))

    def test_channel_nulled_by_later_revision(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
        ]))
        reporter.ingest(make_table([
            order('a', 2, 'u', '2026-06-03', None, operation='correct'),
        ]))

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (0, 0, 0, 1))

    def test_canceled_order_cannot_be_resurrected_by_older_revision(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
            cancel('a', 2),
        ]))
        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
        ]))

        self.assertTrue(reporter.orders['a'].canceled)

        report = reporter.publish('2026-06-03')

        self.assertEqual(counts(report, 'daily'), (0, 0, 0, 0))

    def test_same_revision_same_content_from_prior_batch_is_noop(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
        ]))
        first = reporter.latest_report('2026-06-03')

        result = reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
        ]))

        self.assertEqual(result.changed_order_ids, ())
        self.assertEqual(reporter.latest_report('2026-06-03'), first)

    def test_save_load_roundtrip_preserves_history_and_next_id(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-03', 'A'),
        ]))
        reporter.ingest(make_table([
            order('a', 2, 'u', '2026-06-03', 'B', operation='correct'),
        ]))

        with NamedTemporaryFile(suffix='.json') as file:
            reporter.save(file.name)
            loaded = PsiReporter.load(file.name)

        self.assertEqual(len(loaded.reports_for('2026-06-03')), 2)
        self.assertEqual(loaded.latest_report('2026-06-03').report_id, 2)

        result = loaded.ingest(make_table([
            order('a', 3, 'u', '2026-06-03', 'A', operation='correct'),
        ]))

        self.assertEqual(result.published_reports[0].report_id, 3)

    def test_reference_change_republishes_every_materialized_date(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('r1', 1, 'u', '2026-06-01', 'A'),
            order('d1', 1, 't', '2026-06-03', 'B'),
            order('d2', 1, 't', '2026-06-04', 'B'),
        ]))

        before_3 = reporter.latest_report('2026-06-03')
        before_4 = reporter.latest_report('2026-06-04')

        result = reporter.ingest(make_table([
            order('r2', 1, 'v', '2026-06-02', 'B'),
        ]))

        self.assertEqual(len(result.published_reports), 2)
        self.assertNotEqual(reporter.latest_report('2026-06-03'), before_3)
        self.assertNotEqual(reporter.latest_report('2026-06-04'), before_4)

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'reference'), (1, 1, 0, 0))
        self.assertEqual(counts(reporter.latest_report('2026-06-04'), 'reference'), (1, 1, 0, 0))

    def test_buyer_moved_out_of_reference_period_is_removed(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-01', 'A'),
        ]))
        reporter.ingest(make_table([
            order('a', 2, 'u', '2026-06-10', 'A', operation='correct'),
        ]))

        self.assertEqual(reporter.reference_counts, {'A': 0, 'B': 0, 'other': 0, 'missing': 0})
        self.assertEqual(counts(reporter.latest_report('2026-06-10'), 'daily'), (1, 0, 0, 0))
        self.assertEqual(counts(reporter.latest_report('2026-06-10'), 'reference'), (0, 0, 0, 0))

    def test_buyer_moved_into_reference_period_is_added(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-10', 'A'),
        ]))
        reporter.ingest(make_table([
            order('a', 2, 'u', '2026-06-01', 'A', operation='correct'),
        ]))

        self.assertEqual(reporter.reference_counts, {'A': 1, 'B': 0, 'other': 0, 'missing': 0})

    def test_non_contiguous_report_dates_are_independent(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-01', 'A'),
            order('b', 1, 'u', '2026-06-03', 'A'),
        ]))
        reporter.ingest(make_table([
            order('c', 1, 'v', '2026-06-10', 'B'),
        ]))

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'reference'), (0, 0, 0, 0))
        self.assertEqual(counts(reporter.latest_report('2026-06-10'), 'reference'), (1, 0, 0, 0))


class TestPsiReportAccessors(AgateTestCase):
    def setUp(self):
        reporter = make_reporter()

        reporter.ingest(make_table([
            order('a', 1, 'u', '2026-06-01', 'A'),
            order('b', 1, 'v', '2026-06-03', 'B'),
        ]))

        self.report = reporter.latest_report('2026-06-03')

    def test_bucket_view(self):
        view = self.report.bucket_report('B')

        self.assertEqual(view['daily_count'], 1)
        self.assertEqual(view['reference_count'], 0)
        self.assertEqual(view['contribution'], self.report.contributions['B'])

    def test_bucket_view_rejects_unknown_bucket(self):
        with self.assertRaises(KeyError):
            self.report.bucket_report('C')

    def test_accessors(self):
        self.assertEqual(self.report.daily_count, self.report.daily_counts)
        self.assertEqual(self.report.reference_count, self.report.reference_counts)
        self.assertEqual(self.report.daily_share, self.report.daily_proportions)
        self.assertEqual(self.report.reference_share, self.report.reference_proportions)
        self.assertEqual(self.report.psi_value, self.report.psi)
        self.assertEqual(self.report.psi_total, self.report.psi)


class TestPsiMixedInputRows(AgateTestCase):
    def test_mixed_dict_and_positional_rows(self):
        reporter = make_reporter()

        reporter.ingest([
            ('x', 1, 'add', 'u', '2026-06-03', 'A'),
            {
                'order_id': 'y',
                'revision': 1,
                'operation': 'add',
                'buyer_id': 'v',
                'business_date': '2026-06-03',
                'channel': 'B',
            },
        ])

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (1, 1, 0, 0))

    def test_generator_input(self):
        reporter = make_reporter()

        reporter.ingest(iter([
            ('x', 1, 'add', 'u', '2026-06-03', 'A'),
            ('y', 1, 'add', 'u', '2026-06-03', 'B'),
        ]))

        self.assertEqual(counts(reporter.latest_report('2026-06-03'), 'daily'), (0, 1, 0, 0))

    def test_empty_batch_is_a_noop(self):
        reporter = make_reporter()

        result = reporter.ingest([])

        self.assertEqual(result.changed_order_ids, ())
        self.assertEqual(result.published_reports, ())

    def test_revision_string_is_accepted(self):
        reporter = make_reporter()

        reporter.ingest([
            ('x', '2', 'add', 'u', '2026-06-03', 'A'),
        ])

        self.assertEqual(reporter.orders['x'].revision, 2)
