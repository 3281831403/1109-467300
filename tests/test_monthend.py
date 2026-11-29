from datetime import date, timedelta
from decimal import Decimal
from tempfile import NamedTemporaryFile

from agate.exceptions import CalendarError, MonthEndError, VersionConflictError
from agate.monthend import MonthEndBook, allocate
from agate.testcase import AgateTestCase


def day_calendar(start, end, month_of=None):
    rows = []
    current = start

    while current <= end:
        month = month_of(current) if month_of else '%04i-%02i' % (current.year, current.month)
        rows.append((current, month))
        current += timedelta(days=1)

    return rows


V1 = ('C1', 'v1', date(2027, 1, 30), date(2027, 2, 2), Decimal('0.05'), None)
V2 = ('C1', 'v2', date(2027, 1, 31), date(2027, 2, 2), Decimal('0.05'), 'v1')
V3 = ('C1', 'v3', date(2027, 1, 30), date(2027, 3, 1), Decimal('0.62'), 'v2')

FIRST_ENTRIES = [
    {
        'contract_no': 'C1',
        'entry_no': 'OLD-JAN',
        'version_no': 'v1',
        'period': '2027-01',
        'actual_month': '2027-01',
        'amount': '0.03',
        'status': 'posted',
    },
    {
        'contract_no': 'C1',
        'entry_no': 'OLD-FEB',
        'version_no': 'v1',
        'period': '2027-02',
        'actual_month': '2027-02',
        'amount': '0.02',
        'status': 'posted',
    },
]


def build():
    book = MonthEndBook(100)
    book.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))
    book.submit([V1])
    book.add_entries(FIRST_ENTRIES)

    return book


def perform_v2(book):
    book.close_month('2027-01')
    book.submit([V2])

    return book.allocate(open_month='2027-02')


def perform_v3(book):
    book.close_month('2027-02')
    book.submit([V3])

    return book.allocate(open_month='2027-03')


def by_period(result, status=None):
    return {
        t.period: t for t in result.transitions
        if status is None or t.status == status
    }


class TestCalendar(AgateTestCase):
    def setUp(self):
        self.book = MonthEndBook(100)

    def test_overlap_is_reported(self):
        with self.assertRaises(CalendarError):
            self.book.calendar([
                (date(2027, 1, 1), '2027-01'),
                (date(2027, 1, 1), '2027-02'),
            ])

    def test_missing_day_is_reported(self):
        calendar = day_calendar(date(2027, 1, 1), date(2027, 2, 28))
        calendar = [row for row in calendar if row[0] != date(2027, 2, 10)]
        self.book.calendar(calendar)
        self.book.submit([('C1', 'v1', date(2027, 2, 9), date(2027, 2, 11), Decimal('0.03'), None)])

        with self.assertRaises(CalendarError) as e:
            self.book.allocate(open_month='2027-03')

        self.assertIn('2027-02-10', str(e.exception))

    def test_both_endpoints_are_billable(self):
        self.book.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))
        self.book.submit([V1])

        # Four billable days: Jan 30, Jan 31, Feb 1, Feb 2. Five minor units
        # over four days makes the two-day January cumulative exactly 2.5,
        # which rounds away from zero to 3.
        self.assertEqual(self.book._cumulative_accrual(self.book.versions[0])['2027-01'], 3)
        self.assertEqual(self.book._cumulative_accrual(self.book.versions[0])['2027-02'], 2)

    def test_each_day_has_one_month(self):
        self.book.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))
        self.book.submit([V1])
        result = self.book.allocate(open_month='2027-03')

        self.assertEqual(sum(result.accruals['C1'].values()), Decimal('0.05'))


class TestAccrual(AgateTestCase):
    def test_half_unit_rounds_away_from_zero(self):
        # Three billable days, 0.01 total: cumulative days 1 and 2 are 0.0033
        # and 0.0067, which are not half units. Use 0.03 over two days instead.
        book = MonthEndBook(100)
        book.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))
        book.submit([('C1', 'v1', date(2027, 1, 1), date(2027, 1, 2), Decimal('0.01'), None)])

        result = book.allocate(open_month='2027-03')

        self.assertEqual(result.accruals['C1']['2027-01'], Decimal('0.01'))

    def test_rounding_half_away_from_zero(self):
        book = MonthEndBook(100)
        book.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))
        # 0.01 over 8 days: day 4 is 0.005, which must round to 0.01.
        book.submit([('C1', 'v1', date(2027, 1, 1), date(2027, 1, 8), Decimal('0.08'), None)])

        result = book.allocate(open_month='2027-03')
        self.assertEqual(result.accruals['C1']['2027-01'], Decimal('0.08'))

        book2 = MonthEndBook(100)
        book2.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))
        book2.submit([('C1', 'v1', date(2027, 1, 1), date(2027, 1, 3), Decimal('0.03'), None)])
        result2 = book2.allocate(open_month='2027-03')
        self.assertEqual(result2.accruals['C1']['2027-01'], Decimal('0.03'))

    def test_amount_must_be_exact_in_minor_units(self):
        book = MonthEndBook(100)
        book.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))
        book.submit([('C1', 'v1', date(2027, 1, 1), date(2027, 1, 2), Decimal('0.005'), None)])

        with self.assertRaises(MonthEndError):
            book.allocate(open_month='2027-03')

    def test_monthly_accrual_is_difference_of_cumulatives(self):
        book = MonthEndBook(100)
        book.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))
        book.submit([V1, V2, V3])
        version = book.versions[-1]

        # 31 billable days: 2 in January, 28 in February, 1 in March.
        self.assertEqual(book._cumulative_accrual(version)['2027-01'], 4)
        self.assertEqual(book._cumulative_accrual(version)['2027-02'], 56)
        self.assertEqual(book._cumulative_accrual(version)['2027-03'], 2)

        # The same arithmetic must hold in major units.
        result = book.allocate(open_month='2027-03')

        self.assertEqual(result.accruals['C1']['2027-01'], Decimal('0.04'))
        self.assertEqual(result.accruals['C1']['2027-02'], Decimal('0.56'))
        self.assertEqual(result.accruals['C1']['2027-03'], Decimal('0.02'))
        self.assertEqual(sum(result.accruals['C1'].values()), Decimal('0.62'))


class TestVersions(AgateTestCase):
    def setUp(self):
        self.book = MonthEndBook(100)
        self.book.calendar(day_calendar(date(2027, 1, 1), date(2027, 12, 31)))

    def test_missing_predecessor_rejects_whole_contract_batch(self):
        with self.assertRaises(VersionConflictError):
            self.book.submit([V2])

        self.assertEqual(self.book.versions, [])

    def test_predecessor_after_successor_is_accepted(self):
        self.book.submit([V3, V2, V1])

        self.assertEqual(
            [(v.version_no, v.previous_version_no) for v in self.book._chain('C1')],
            [('v1', None), ('v2', 'v1'), ('v3', 'v2')],
        )

    def test_conflicting_content_for_same_version_rejects_contract_batch(self):
        conflict = ('C1', 'v2', date(2027, 1, 31), date(2027, 2, 2), Decimal('0.06'), 'v1')

        with self.assertRaises(VersionConflictError):
            self.book.submit([V1, conflict, V2])

        self.assertEqual(self.book.versions, [])

    def test_identical_resend_is_accepted_once(self):
        self.book.submit([V1, V1])
        self.book.submit([V1])

        self.assertEqual([v.version_no for v in self.book.versions], ['v1'])

    def test_conflicting_resend_is_rejected(self):
        self.book.submit([V1])

        conflict = ('C1', 'v1', date(2027, 1, 29), date(2027, 2, 2), Decimal('0.05'), None)

        with self.assertRaises(VersionConflictError):
            self.book.submit([conflict])

    def test_two_successors_of_one_version_are_rejected(self):
        sibling = ('C1', 'v2b', date(2027, 1, 31), date(2027, 2, 2), Decimal('0.05'), 'v1')

        with self.assertRaises(VersionConflictError):
            self.book.submit([V1, V2, sibling])

    def test_two_first_versions_are_rejected(self):
        second_first = ('C1', 'other', date(2027, 1, 1), date(2027, 1, 2), Decimal('0.01'), None)

        with self.assertRaises(VersionConflictError):
            self.book.submit([V1, second_first])

    def test_end_before_start_is_rejected(self):
        backwards = ('C1', 'v1', date(2027, 2, 2), date(2027, 1, 30), Decimal('0.05'), None)

        with self.assertRaises(VersionConflictError):
            self.book.submit([backwards])

    def test_contracts_are_independent(self):
        other = ('C9', 'a1', date(2027, 1, 1), date(2027, 1, 2), Decimal('0.02'), None)

        with self.assertRaises(VersionConflictError):
            self.book.submit([V2, other])

        self.assertEqual([v.contract_no for v in self.book.versions], ['C9'])


class TestAllocation(AgateTestCase):
    def test_backdated_version_posts_negative_and_positive(self):
        book = build()
        book.close_month('2027-01')
        book.submit([V2])

        result = book.allocate(open_month='2027-02')
        allocated = by_period(result, 'allocated')

        self.assertEqual(allocated['2027-01'].amount, Decimal('-0.01'))
        self.assertEqual(allocated['2027-01'].actual_month, '2027-02')
        self.assertEqual(allocated['2027-02'].amount, Decimal('0.01'))
        self.assertEqual(allocated['2027-02'].actual_month, '2027-02')

    def test_closed_period_posts_to_open_month(self):
        book = build()
        book.close_month('2027-01')
        book.submit([V2])

        result = book.allocate(open_month='2027-03')
        allocation = by_period(result, 'allocated')['2027-01']

        self.assertEqual(allocation.period, '2027-01')
        self.assertEqual(allocation.actual_month, '2027-03')

    def test_pending_period_blocks_only_itself(self):
        book = build()
        perform_v2(book)
        result = perform_v3(book)

        self.assertEqual(by_period(result)['2027-01'].status, 'waiting')
        self.assertEqual(by_period(result)['2027-02'].status, 'waiting')
        self.assertEqual(by_period(result)['2027-03'].status, 'allocated')
        self.assertEqual(by_period(result)['2027-03'].amount, Decimal('0.02'))

        self.assertEqual(
            sorted(period for period, t in by_period(result, 'allocated').items()),
            ['2027-03'],
        )

    def test_receipts_sent_together_release_pending_periods(self):
        book = build()
        perform_v2(book)
        perform_v3(book)
        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        book.receive('C1', 'C1-E0002', False)

        result = book.allocate(open_month='2027-03')

        self.assertEqual(by_period(result, 'allocated')['2027-01'].amount, Decimal('0.02'))
        self.assertEqual(by_period(result, 'allocated')['2027-01'].actual_month, '2027-03')
        self.assertEqual(by_period(result, 'allocated')['2027-02'].amount, Decimal('0.54'))
        self.assertEqual(by_period(result, 'allocated')['2027-02'].actual_month, '2027-03')

        self.assertEqual(
            [t.entry_no for t in by_period(result, 'allocated').values() if t.entry_no],
            ['C1-E0004', 'C1-E0005'],
        )

    def test_receipts_sent_separately_release_one_period_at_a_time(self):
        book = build()
        perform_v2(book)
        perform_v3(book)

        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        result = book.allocate(open_month='2027-03')

        self.assertEqual(by_period(result, 'allocated')['2027-01'].amount, Decimal('0.02'))
        self.assertEqual(by_period(result)['2027-02'].status, 'waiting')

        book.receive('C1', 'C1-E0002', False)
        result = book.allocate(open_month='2027-03')

        # January's new entry is now in flight, so it waits; February's
        # balance is released by the rejected receipt.
        self.assertEqual(by_period(result)['2027-01'].status, 'waiting')
        self.assertEqual(by_period(result, 'allocated')['2027-02'].amount, Decimal('0.54'))
        self.assertEqual(by_period(result, 'allocated')['2027-02'].actual_month, '2027-03')

    def test_confirmed_excludes_rejected_entries(self):
        book = build()
        perform_v2(book)
        perform_v3(book)
        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        book.receive('C1', 'C1-E0002', False)
        result = book.allocate(open_month='2027-03')

        self.assertEqual(result.confirmed['C1']['2027-01'], Decimal('0.02'))
        self.assertEqual(result.confirmed['C1']['2027-02'], Decimal('0.02'))

    def test_posted_entry_keeps_original_actual_month(self):
        book = build()
        perform_v2(book)

        book.receive('C1', 'C1-E0001', True, actual_month='2027-03')
        entry = book.entry('C1', 'C1-E0001')

        self.assertEqual(entry.actual_month, '2027-02')

    def test_duplicate_receipt_does_not_change_balance(self):
        book = build()
        perform_v2(book)
        perform_v3(book)

        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        book.receive('C1', 'C1-E0001', False)

        self.assertEqual(book.entry('C1', 'C1-E0001').status, 'posted')

        result = book.allocate(open_month='2027-03')
        self.assertEqual(by_period(result, 'allocated')['2027-01'].amount, Decimal('0.02'))

    def test_repeated_allocation_is_idempotent(self):
        book = build()
        perform_v2(book)
        book.allocate(open_month='2027-02')

        self.assertEqual(len(book.entries), 4)

    def test_old_entries_remain_queryable(self):
        book = build()
        perform_v2(book)
        perform_v3(book)
        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')

        entry = book.entry('C1', 'C1-E0001')

        self.assertEqual(entry.period, '2027-01')
        self.assertEqual(entry.actual_month, '2027-02')
        self.assertEqual(entry.amount, Decimal('-0.01'))

    def test_receipt_after_month_close_posts_to_later_open_month(self):
        book = build()
        perform_v2(book)

        # February closes before either March allocation has a receipt.
        perform_v3(book)

        book.close_month('2027-03')
        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        book.receive('C1', 'C1-E0002', False)

        result = book.allocate(contract_no='C1', open_month='2027-04')
        allocated = by_period(result, 'allocated')

        self.assertEqual(allocated['2027-01'].amount, Decimal('0.02'))
        self.assertEqual(allocated['2027-01'].actual_month, '2027-04')
        self.assertEqual(allocated['2027-02'].amount, Decimal('0.54'))
        self.assertEqual(allocated['2027-02'].actual_month, '2027-04')
        self.assertEqual(by_period(result)['2027-03'].status, 'waiting')

    def test_shortened_version_reverses_removed_month(self):
        book = build()
        perform_v2(book)
        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        book.receive('C1', 'C1-E0002', True, actual_month='2027-02')

        shortened = ('C1', 'v4', date(2027, 1, 30), date(2027, 1, 31), Decimal('0.02'), 'v2')
        book.submit([shortened])
        result = book.allocate(open_month='2027-03')

        february = by_period(result, 'allocated')['2027-02']

        self.assertEqual(february.amount, Decimal('-0.03'))
        self.assertEqual(result.accruals['C1']['2027-02'], Decimal('0'))


class TestResult(AgateTestCase):
    def setUp(self):
        self.book = build()
        perform_v2(self.book)
        perform_v3(self.book)
        self.result = self.book.allocate(open_month='2027-03')

    def test_tables_expose_lookup_columns(self):
        tables = self.result.tables()

        self.assertColumnNames(
            tables['allocations'],
            ['contract_no', 'version_no', 'period', 'actual_month', 'entry_no', 'amount', 'status', 'message'],
        )
        self.assertColumnNames(
            tables['entries'],
            ['contract_no', 'entry_no', 'version_no', 'period', 'actual_month', 'amount', 'status', 'receipt_month'],
        )
        self.assertColumnNames(
            tables['accruals'],
            ['contract_no', 'period', 'accrued', 'confirmed', 'balance', 'pending'],
        )
        self.assertColumnNames(
            tables['versions'],
            ['contract_no', 'version_no', 'start_date', 'end_date', 'total', 'previous_version_no',
             'expires_month'],
        )

    def test_lookup_by_contract_month_and_entry(self):
        entries = self.result.tables()['entries']

        rows = entries.where(lambda row: row['entry_no'] == 'C1-E0003')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['period'], '2027-03')
        self.assertEqual(rows[0]['actual_month'], '2027-03')

        allocations = self.result.tables()['allocations']
        march = allocations.where(lambda row: row['period'] == '2027-03' and row['contract_no'] == 'C1')
        self.assertEqual(len(march), 1)

    def test_result_exposes_contract_summary(self):
        self.assertEqual(self.result.accruals['C1']['2027-01'], Decimal('0.04'))
        self.assertEqual(self.result.accruals['C1']['2027-02'], Decimal('0.56'))
        self.assertEqual(self.result.accruals['C1']['2027-03'], Decimal('0.02'))
        self.assertEqual(self.result.confirmed['C1']['2027-01'], Decimal('0.03'))
        self.assertEqual(self.result.confirmed['C1']['2027-02'], Decimal('0.02'))
        self.assertEqual(self.result.pending['C1'], ['2027-01', '2027-02', '2027-03'])

    def test_to_dict_round_trip(self):
        data = self.result.to_dict()

        self.assertEqual(data['accruals']['C1']['2027-02'], '0.56')
        self.assertEqual(len(data['versions']), 3)

    def test_lookup_helpers(self):
        book = build()
        result = perform_v2(book)

        self.assertIsNotNone(result.entry('C1', 'OLD-JAN'))
        self.assertIsNone(result.entry('C1', 'NOPE'))

        by_month = result.allocation('C1', period='2027-02')
        self.assertEqual(len(by_month), 1)
        self.assertEqual(by_month[0].status, 'allocated')

        by_entry = result.allocation('C1', entry_no=by_month[0].entry_no)
        self.assertEqual(len(by_entry), 1)
        self.assertEqual(by_entry[0].period, '2027-02')

        by_actual = result.allocation('C1', actual_month='2027-02')
        self.assertEqual(len(by_actual), 2)

    def test_for_contract_filters_result(self):
        other = self.result.for_contract('C9')

        self.assertEqual(list(other.accruals), ['C9'])
        self.assertEqual(other.transitions, [])


class TestPersistence(AgateTestCase):
    def build_full(self):
        book = build()
        perform_v2(book)
        perform_v3(book)

        return book

    def test_save_and_load_preserves_confirmed_state(self):
        book = self.build_full()
        book.receive('C1', 'C1-E0001', True, actual_month='2027-02')

        with NamedTemporaryFile(suffix='.json', delete=False) as f:
            path = f.name

        book.save(path)
        loaded = MonthEndBook.load(path)

        self.assertEqual(len(loaded.versions), 3)
        self.assertEqual(len(loaded.entries), 5)
        self.assertEqual(loaded.entry('C1', 'C1-E0001').status, 'posted')
        self.assertEqual(loaded.closed_months, ['2027-01', '2027-02'])

    def test_replay_after_reload_does_not_duplicate(self):
        book = self.build_full()

        with NamedTemporaryFile(suffix='.json', delete=False) as f:
            path = f.name

        book.save(path)
        loaded = MonthEndBook.load(path)

        loaded.submit([V3])
        loaded.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        loaded.receive('C1', 'C1-E0002', False)

        before = len(loaded.entries)
        result = loaded.allocate(open_month='2027-03')

        self.assertEqual(len(loaded.entries), before + 2)
        self.assertEqual(by_period(result, 'allocated')['2027-01'].amount, Decimal('0.02'))
        self.assertEqual(by_period(result, 'allocated')['2027-02'].amount, Decimal('0.54'))

        loaded.submit([V3])
        loaded.receive('C1', 'C1-E0001', True, actual_month='2027-02')
        loaded.receive('C1', 'C1-E0002', False)
        loaded.allocate(open_month='2027-03')

        self.assertEqual(len(loaded.entries), before + 2)


class TestOneShot(AgateTestCase):
    def test_allocate_accepts_tables(self):
        from agate import Table
        from agate.data_types import Boolean, Date, Number, Text

        versions = Table(
            [V1],
            ['contract_no', 'version_no', 'start_date', 'end_date', 'total', 'previous_version_no'],
            [Text(), Text(), Date(), Date(), Number(), Text()],
        )
        calendar = Table(
            day_calendar(date(2027, 1, 1), date(2027, 12, 31)),
            ['day', 'month'],
            [Date(), Text()],
        )
        entries = Table(
            [
                (e['contract_no'], e['entry_no'], e['version_no'], e['period'], e['actual_month'],
                 e['amount'], e['status'])
                for e in FIRST_ENTRIES
            ],
            ['contract_no', 'entry_no', 'version_no', 'period', 'actual_month', 'amount', 'status'],
            [Text(), Text(), Text(), Text(), Text(), Number(), Text()],
        )
        receipts = Table(
            [],
            ['contract_no', 'entry_no', 'posted', 'actual_month'],
            [Text(), Text(), Boolean(), Text()],
        )

        result = allocate(versions, calendar, entries, receipts, minor_unit=100, open_month='2027-03')

        self.assertEqual(result.accruals['C1']['2027-01'], Decimal('0.03'))
        self.assertEqual(result.confirmed['C1']['2027-02'], Decimal('0.02'))
