import unittest

import jmespath
from jmespath import exceptions


EXPRESSION = (
    'map(&join(`"🧾"`, tags), reverse(batches[].rows[] | [?live].merge('
    '{tags: reverse(raw)}, {tags: reverse("标\\u7b7e" || `[7]`)})))'
)

EXPECTED_RESULT = ['末🧾正常🧾首', '后🧾先']


def example_data(second_tags, first_tags=None):
    if first_tags is None:
        first_tags = ['先', 7, '后']
    return {
        'batches': [
            {'rows': [
                {'live': True, '标签': first_tags, 'raw': [7]},
            ]},
            {'rows': [
                {'live': False, '标签': [7], 'raw': [7]},
                {'live': True, '标签': second_tags, 'raw': [7]},
            ]},
        ]
    }


class TestTypeErrorLocations(unittest.TestCase):
    def setUp(self):
        self.options = jmespath.Options(track_locations=True)

    def search(self, data):
        return jmespath.search(EXPRESSION, data, options=self.options)

    def assert_error(self, second_tags, pointer=None, source_range=None):
        with self.assertRaises(exceptions.JMESPathTypeError) as e:
            self.search(example_data(second_tags))
        error = e.exception
        self.assertEqual(error.current_value, 7)
        self.assertEqual(error.call_range, [5, 22])
        self.assertEqual(error.argument_range, [17, 21])
        self.assertEqual(error.data_pointer, pointer)
        self.assertEqual(error.source_range, source_range)
        return error

    def test_first_bad_element_in_last_record(self):
        self.assert_error([7, '正常', 7],
                          pointer='/batches/1/rows/1/标签/2')

    def test_first_bad_element_changes_after_edit(self):
        self.assert_error([7, '正常', '末'],
                          pointer='/batches/1/rows/1/标签/0')

    def test_bad_value_from_literal(self):
        self.assert_error([], source_range=[115, 120])

    def test_first_bad_element_moves_to_first_record(self):
        self.assert_error(['首', '正常', '末'],
                          pointer='/batches/0/rows/0/标签/1')

    def test_overridden_value_uses_the_value_that_was_read(self):
        data = example_data([7, '正常', '末'])
        data['batches'][1]['rows'][1]['raw'] = [7, '正常', '末']
        with self.assertRaises(exceptions.JMESPathTypeError) as e:
            self.search(data)
        self.assertEqual(e.exception.data_pointer,
                         '/batches/1/rows/1/标签/0')

    def test_successful_query_returns_expected_value(self):
        result = self.search(example_data(['首', '正常', '末'],
                                          first_tags=['先', '后']))
        self.assertEqual(result, EXPECTED_RESULT)

    def test_location_is_a_dict_like_payload(self):
        error = self.assert_error(
            [7, '正常', 7], pointer='/batches/1/rows/1/标签/2')
        self.assertIsInstance(error, exceptions.JMESPathTypeError)
        self.assertEqual(error.location['call_range'], [5, 22])
        self.assertEqual(error.location['argument_range'], [17, 21])
        self.assertEqual(error.location['data_pointer'],
                         '/batches/1/rows/1/标签/2')

    def test_four_failures_share_call_and_argument_ranges(self):
        ranges = []
        pointers = [
            ('/batches/1/rows/1/标签/2', None),
            ('/batches/1/rows/1/标签/0', None),
            (None, [115, 120]),
            ('/batches/0/rows/0/标签/1', None),
        ]
        for tags, (pointer, source_range) in zip(
                ([7, '正常', 7], [7, '正常', '末'], [],
                 ['首', '正常', '末']), pointers):
            error = self.assert_error(
                tags, pointer=pointer, source_range=source_range)
            ranges.append((error.call_range, error.argument_range))
        self.assertEqual(ranges, [([5, 22], [17, 21])] * 4)


class TestLocationsAreOptional(unittest.TestCase):
    def test_errors_have_no_locations_by_default(self):
        with self.assertRaises(exceptions.JMESPathTypeError) as e:
            jmespath.search(EXPRESSION,
                            example_data([7, '正常', 7]))
        error = e.exception
        self.assertIsNone(error.location)
        self.assertIsNone(error.call_range)
        self.assertIsNone(error.argument_range)
        self.assertIsNone(error.data_pointer)
        self.assertIsNone(error.source_range)

    def test_original_error_message_is_preserved(self):
        with self.assertRaises(exceptions.JMESPathTypeError) as e:
            jmespath.search(EXPRESSION, example_data([7, '正常', 7]))
        self.assertEqual(
            str(e.exception),
            'In function join(), invalid type for value: 7, '
            "expected one of: ['array-string'], received: \"int\"")

    def test_without_tracking_returns_regular_values(self):
        result = jmespath.search(
            EXPRESSION,
            example_data(['首', '正常', '末'], first_tags=['先', '后']))
        self.assertEqual(result, EXPECTED_RESULT)

    def test_expression_search_accepts_tracking_options(self):
        compiled = jmespath.compile(EXPRESSION)
        result = compiled.search(
            example_data(['首', '正常', '末'], first_tags=['先', '后']),
            options=jmespath.Options(track_locations=True))
        self.assertEqual(result, EXPECTED_RESULT)


class TestArgumentLocations(unittest.TestCase):
    def setUp(self):
        self.options = jmespath.Options(track_locations=True)

    def assert_location(self, expression, data, call_range,
                        argument_range, pointer=None, source_range=None):
        with self.assertRaises(exceptions.JMESPathTypeError) as e:
            jmespath.search(expression, data, options=self.options)
        error = e.exception
        self.assertEqual(error.call_range, call_range)
        self.assertEqual(error.argument_range, argument_range)
        self.assertEqual(error.data_pointer, pointer)
        self.assertEqual(error.source_range, source_range)
        return error

    def test_non_array_argument(self):
        self.assert_location(
            'length(a)', {'a': True}, [0, 9], [7, 8], pointer='/a')

    def test_second_function_argument(self):
        self.assert_location(
            'join(a, b)', {'a': ',', 'b': 1},
            [0, 10], [8, 9], pointer='/b')

    def test_literal_argument_reports_source_range(self):
        self.assert_location(
            'join(`2`, @)', ['a'], [0, 12], [5, 8],
            source_range=[5, 8])

    def test_array_literal_reports_element_in_literal(self):
        self.assert_location(
            'join(`","`, `[1]`)', None, [0, 18], [12, 17],
            source_range=[12, 17])

    def test_quoted_field_pointer_escapes_slashes(self):
        self.assert_location(
            'length(a."x/y")', {'a': {'x/y': 2}},
            [0, 15], [7, 14], pointer='/a/x~1y')

    def test_argument_expression_range_includes_parentheses(self):
        self.assert_location(
            'length((a))', {'a': 2}, [0, 11], [7, 10], pointer='/a')

    def test_argument_expression_range_with_index(self):
        self.assert_location(
            'length(a[0])', {'a': [2]}, [0, 12], [7, 11], pointer='/a/0')

    def test_array_subtype_reports_first_bad_element(self):
        error = self.assert_location(
            'join(`","`, a)', {'a': ['ok', 1, 2]},
            [0, 14], [12, 13], pointer='/a/1')
        self.assertEqual(error.current_value, 1)

    def test_custom_function_reports_location(self):
        class CustomFunctions(jmespath.functions.Functions):
            @jmespath.functions.signature({'types': ['number']})
            def _func_needs_number(self, value):
                return value

        options = jmespath.Options(
            track_locations=True, custom_functions=CustomFunctions())
        with self.assertRaises(exceptions.JMESPathTypeError) as e:
            jmespath.search('needs_number(a)', {'a': 'x'},
                            options=options)
        self.assertEqual(e.exception.data_pointer, '/a')

    def test_sort_by_expref_error_points_at_source(self):
        error = self.assert_location(
            'sort_by(items, &x)',
            {'items': [{'x': 1}, {'x': True}]},
            [0, 18], [15, 17], pointer='/items/1/x')
        self.assertEqual(error.current_value, True)


if __name__ == '__main__':
    unittest.main()
