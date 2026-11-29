import io
import warnings
from decimal import Decimal

from agate import (FormBook, FormCheck, FormConflictError, FormError, FormPlacementError, FormSubmission,
                   FormVersion, Number, Table, TableSet, Text)
from agate.testcase import AgateTestCase


COLUMNS = {
    'work_order': 'wo',
    'project': 'project',
    'check': 'check',
    'number': 'number',
    'text': 'text',
}

DETAIL_COLUMNS = ['wo', 'project', 'check', 'number', 'text']
DETAIL_TYPES = [Text(cast_nulls=False), Text(cast_nulls=False), Text(cast_nulls=False), Number(),
                Text(cast_nulls=False)]


def details(reading=12, batch='0012', recheck=True):
    table = Table(
        [('R7', 'P1', 'reading', reading, None), ('R7', 'P1', 'batch', None, batch)],
        DETAIL_COLUMNS,
        DETAIL_TYPES,
    )
    tables = [table]
    names = ['初检']

    if recheck:
        recheck_table = Table([('R7', 'P1', 'reading', 0, None)], DETAIL_COLUMNS, DETAIL_TYPES)
        tables.append(recheck_table)
        names.append('复检')

    return TableSet([TableSet(tables, names)], ['东站'])


def checks():
    return [FormCheck('reading', '项目', Number), FormCheck('batch', '项目', Text)]


def dispatch(reading=12, version='v1', order=None):
    if order is None:
        ordered = checks()
    else:
        by_check = {check.check: check for check in checks()}
        ordered = [by_check[name] for name in order]

    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return details(reading=reading).dispatch(ordered, version, **COLUMNS)


def submission(rows, column_names, types, version, site, round, submission_id=None):
    return FormSubmission(Table(rows, column_names, types), version, site, round, submission_id)


class TestDispatch(AgateTestCase):
    def test_headers_are_unique_and_shared(self):
        version = dispatch()

        self.assertSequenceEqual(version.column_names, ('项目', '项目_2', '项目_3'))
        self.assertSequenceEqual(version.header_checks['项目_2'].check, 'reading')
        self.assertSequenceEqual(version.header_checks['项目_3'].check, 'batch')

        for site, tables in version.items():
            for round_name, table in tables.items():
                self.assertSequenceEqual(table.column_names, version.column_names)
                self.assertColumnTypes(table, [Text, Number, Text])

    def test_missing_check_still_gets_column(self):
        version = dispatch()

        self.assertSequenceEqual(version['东站']['复检'].column_names, ('项目', '项目_2', '项目_3'))
        self.assertRows(version['东站']['复检'], [('P1', 0, None)])

    def test_text_keeps_leading_zeroes_and_number_zero(self):
        version = dispatch()

        self.assertEqual(version['东站']['初检'].rows[0]['项目_3'], '0012')
        self.assertEqual(version['东站']['复检'].rows[0]['项目_2'], Decimal(0))

    def test_order_changes_mapping(self):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            version = FormVersion('v2', [FormCheck('batch', '项目', Text), FormCheck('reading', '项目', Number)],
                                  details(reading=13), work_order='wo', project='project', check='check',
                                  number='number', text='text')

        self.assertEqual(version.header_checks['项目_2'].check, 'batch')
        self.assertEqual(version.header_checks['项目_3'].check, 'reading')
        self.assertRows(version['东站']['初检'], [('P1', '0012', 13)])


    def test_optional_work_order_column(self):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            version = FormVersion('v1', checks(), details(), include_work_order=True, **COLUMNS)

        self.assertSequenceEqual(version.column_names, ('工单号', '项目', '项目_2', '项目_3'))
        self.assertRows(version['东站']['初检'], [('R7', 'P1', 12, '0012')])

        returned = submission(
            [('R7', 14)],
            ['工单号', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '初检',
        )
        result = version.backfill(details(), [returned], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 14, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])

    def test_checks_can_be_named_project(self):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            version = FormVersion(
                'v1',
                [FormCheck('reading', '项目', Number), FormCheck('batch', '项目', Text)],
                details(),
                **COLUMNS
            )

        self.assertSequenceEqual(version.column_names, ('项目', '项目_2', '项目_3'))
        self.assertEqual(version.header_checks['项目_2'].check, 'reading')


    def test_submission_containers(self):
        version = dispatch()

        returned = Table(
            [('P1', 14)],
            ['项目', '项目_2'],
            [Text(cast_nulls=False), Number()],
            row_names=['R7'],
        )
        tableset = TableSet([TableSet([returned], ['初检'])], ['东站'])

        for submissions in (tableset, {'v1': tableset}, [tableset]):
            result = version.backfill(details(), submissions, columns=COLUMNS)
            self.assertRows(result['东站']['初检'], [
                ('R7', 'P1', 'reading', 14, None),
                ('R7', 'P1', 'batch', None, '0012'),
            ])

    def test_table_and_tableset_methods(self):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            version = details().dispatch(checks(), 'v1', **COLUMNS)

        returned = submission(
            [('R7', 14)],
            ['wo', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '初检',
        )

        result = details().backfill([returned], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 14, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])
        self.assertEqual(version.version, 'v1')

    def test_number_zero_is_a_value(self):
        version = dispatch()

        unchanged = submission(
            [('R7', 0)],
            ['wo', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '复检',
        )
        result = version.backfill(details(), [unchanged], columns=COLUMNS)
        self.assertRows(result['东站']['复检'], [('R7', 'P1', 'reading', 0, None)])

        zero = submission(
            [('R7', 0)],
            ['wo', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '初检',
        )
        result = version.backfill(details(), [zero], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 0, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])

        cleared = submission(
            [('R7', None)],
            ['wo', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '复检',
        )
        result = version.backfill(details(), [cleared], columns=COLUMNS)
        self.assertRows(result['东站']['复检'], [('R7', 'P1', 'reading', None, None)])


    def test_text_zeroes_are_compared_as_text(self):
        version = dispatch()

        returned = submission(
            [('R7', '0012')],
            ['wo', '项目_3'],
            [Text(cast_nulls=False), Text(cast_nulls=False)],
            'v1', '东站', '初检',
        )
        result = version.backfill(details(), [returned], columns=COLUMNS)

        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 12, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])

        changed = submission(
            [('R7', '12')],
            ['wo', '项目_3'],
            [Text(cast_nulls=False), Text(cast_nulls=False)],
            'v1', '东站', '初检',
        )
        result = version.backfill(details(), [changed], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 12, None),
            ('R7', 'P1', 'batch', None, '12'),
        ])


class TestSaveLoad(AgateTestCase):
    def test_round_trip(self):
        version = dispatch()
        output = io.StringIO()
        version.save(output)
        output.seek(0)

        loaded = FormVersion.load(output)

        self.assertEqual(loaded.version, 'v1')
        self.assertSequenceEqual(loaded.column_names, version.column_names)
        self.assertEqual(loaded.header_checks['项目_2'].check, 'reading')
        self.assertEqual(loaded.header_checks['项目_3'].check, 'batch')

        for site in version.keys():
            for round_name in version[site].keys():
                self.assertRows(loaded[site][round_name], [tuple(row) for row in version[site][round_name].rows])

    def test_book_round_trip(self):
        first = dispatch(version='v1')
        second = dispatch(reading=13, version='v2')

        output = io.StringIO()
        FormBook([first, second]).save(output)
        output.seek(0)
        book = FormBook.load(output)

        self.assertSequenceEqual(list(book.keys()), ['v1', 'v2'])


class TestBackfill(AgateTestCase):
    def test_example(self):
        version = dispatch()
        output = io.StringIO()
        version.save(output)
        output.seek(0)
        loaded = FormVersion.load(output)

        second = dispatch(reading=13, version='v2', order=['batch', 'reading'])

        first_return = submission(
            [('R7', 'P1', 12, '')],
            ['wo', '项目', '项目_2', '项目_3'],
            [Text(cast_nulls=False), Text(cast_nulls=False), Number(), Text(cast_nulls=False)],
            'v1', '东站', '初检', 1,
        )
        second_return = submission(
            [('R7', 14)],
            ['wo', '项目_3'],
            [Text(cast_nulls=False), Number()],
            'v2', '东站', '初检', 2,
        )

        result = loaded.backfill(details(reading=13), [first_return, second_return], columns=COLUMNS)

        self.assertSequenceEqual(result['东站']['初检'].column_names, DETAIL_COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 14, None),
            ('R7', 'P1', 'batch', None, None),
        ])
        self.assertRows(result['东站']['复检'], [('R7', 'P1', 'reading', 0, None)])

    def test_conflict_between_versions(self):
        first = dispatch()
        second = dispatch(reading=13, version='v2', order=['batch', 'reading'])

        first_return = submission(
            [('R7', '', 12)],
            ['wo', '项目_3', '项目_2'],
            [Text(cast_nulls=False), Text(cast_nulls=False), Number()],
            'v1', '东站', '初检', 1,
        )
        second_return = submission(
            [('R7', '0013', 14)],
            ['wo', '项目_2', '项目_3'],
            [Text(cast_nulls=False), Text(cast_nulls=False), Number()],
            'v2', '东站', '初检', 2,
        )

        with self.assertRaises(FormConflictError) as context:
            first.backfill(details(reading=13), [first_return, second_return], columns=COLUMNS)

        errors = context.exception.errors
        targets = {(error['site'], error['round'], error['work_order'], error['check']) for error in errors}
        self.assertIn(('东站', '初检', 'R7', 'batch'), targets)
        self.assertTrue(all(error['header'] in ('项目_2', '项目_3') for error in errors))

    def test_placement_error(self):
        version = dispatch()
        returned = submission(
            [('R7', 'X')],
            ['wo', '项目_3'],
            [Text(cast_nulls=False), Text(cast_nulls=False)],
            'v1', '东站', '复检',
        )

        with self.assertRaises(FormPlacementError) as context:
            version.backfill(details(), [returned], columns=COLUMNS)

        error = context.exception.errors[0]
        self.assertEqual(
            (error['site'], error['round'], error['work_order'], error['check'], error['header']),
            ('东站', '复检', 'R7', 'batch', '项目_3'),
        )

    def test_padding_blank_stays_blank(self):
        version = dispatch()
        returned = submission(
            [('R7', '')],
            ['wo', '项目_3'],
            [Text(cast_nulls=False), Text(cast_nulls=False)],
            'v1', '东站', '复检',
        )

        result = version.backfill(details(), [returned], columns=COLUMNS)
        self.assertRows(result['东站']['复检'], [('R7', 'P1', 'reading', 0, None)])

    def test_clear_value(self):
        version = dispatch()
        returned = submission(
            [('R7', None)],
            ['wo', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '初检',
        )

        result = version.backfill(details(), [returned], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', None, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])

    def test_omitted_keeps_current(self):
        version = dispatch()
        returned = submission(
            [('R7', 12)],
            ['wo', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '初检',
        )

        result = version.backfill(details(), [returned], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 12, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])

    def test_stale_conflict(self):
        version = dispatch()
        returned = submission(
            [('R7', 15)],
            ['wo', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '初检',
        )

        with self.assertRaises(FormConflictError):
            version.backfill(details(reading=13), [returned], columns=COLUMNS)

    def test_stale_compatible(self):
        version = dispatch()
        returned = submission(
            [('R7', 13)],
            ['wo', '项目_2'],
            [Text(cast_nulls=False), Number()],
            'v1', '东站', '初检',
        )

        result = version.backfill(details(reading=13), [returned], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 13, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])

    def test_project_mismatch(self):
        version = dispatch()
        returned = submission(
            [('R7', 'P9', 14)],
            ['wo', '项目', '项目_2'],
            [Text(cast_nulls=False), Text(cast_nulls=False), Number()],
            'v1', '东站', '初检',
        )

        with self.assertRaises(FormError) as context:
            version.backfill(details(), [returned], columns=COLUMNS)

        self.assertEqual(context.exception.errors[0]['kind'], 'project')

    def test_reordered_columns_and_rows(self):
        version = dispatch()
        returned = submission(
            [(14, 'R7')],
            ['项目_2', 'wo'],
            [Number(), Text(cast_nulls=False)],
            'v1', '东站', '初检',
        )

        result = version.backfill(details(), [returned], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 14, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])

    def test_nothing_changes_on_error(self):
        version = dispatch()
        returned = submission(
            [('R7', 'X', 14)],
            ['wo', '项目_3', '项目_2'],
            [Text(cast_nulls=False), Text(cast_nulls=False), Number()],
            'v1', '东站', '复检',
        )
        before = details()

        with self.assertRaises(FormError):
            version.backfill(before, [returned], columns=COLUMNS)

        self.assertRows(before['东站']['初检'], [tuple(row) for row in details()['东站']['初检'].rows])

    def test_work_order_can_be_row_name(self):
        version = dispatch()
        returned = Table(
            [(14,)],
            ['项目_2'],
            [Number()],
            row_names=['R7'],
        )

        result = version.backfill(details(), [FormSubmission(returned, 'v1', '东站', '初检')], columns=COLUMNS)
        self.assertRows(result['东站']['初检'], [
            ('R7', 'P1', 'reading', 14, None),
            ('R7', 'P1', 'batch', None, '0012'),
        ])

    def test_submission_order_does_not_matter(self):
        first = dispatch()
        second = dispatch(reading=13, version='v2', order=['batch', 'reading'])

        first_return = submission(
            [('R7', 'P1', 12, '')],
            ['wo', '项目', '项目_2', '项目_3'],
            [Text(cast_nulls=False), Text(cast_nulls=False), Number(), Text(cast_nulls=False)],
            'v1', '东站', '初检', 1,
        )
        second_return = submission(
            [('R7', 14)],
            ['wo', '项目_3'],
            [Text(cast_nulls=False), Number()],
            'v2', '东站', '初检', 2,
        )

        for submissions in ([first_return, second_return], [second_return, first_return]):
            result = first.backfill(details(reading=13), submissions, columns=COLUMNS)
            self.assertRows(result['东站']['初检'], [
                ('R7', 'P1', 'reading', 14, None),
                ('R7', 'P1', 'batch', None, None),
            ])

    def test_result_keeps_grouping_and_order(self):
        version = dispatch()
        result = version.backfill(details(), [], columns=COLUMNS)

        self.assertSequenceEqual(result.keys(), details().keys())
        self.assertSequenceEqual(result['东站'].keys(), details()['东站'].keys())
        self.assertColumnTypes(result['东站']['初检'], [Text, Text, Text, Number, Text])
