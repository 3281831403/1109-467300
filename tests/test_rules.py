import json
import unittest

import jmespath
from jmespath import exceptions
from jmespath import functions
from jmespath import rules
from jmespath.visitor import Options


class NormalizeFunctions(functions.Functions):
    """Functions used by a worker for one function configuration."""

    def __init__(self, normalized):
        self.normalized = normalized

    @functions.signature({'types': ['string']})
    def _func_normalize(self, value):
        return self.normalized


class TestVariables(unittest.TestCase):
    def test_variable_can_be_bound_and_resolved(self):
        package = jmespath.compile('$value').bind(value='hello')
        self.assertEqual(package.search(None), 'hello')

    def test_variable_can_be_used_in_expression(self):
        package = jmespath.compile(
            'normalize(code) == $zone').bind(
                zone='north')
        package = package.bind(function_config='functions')
        options = Options(function_configs={
            'functions': NormalizeFunctions('north')})
        self.assertTrue(package.search({'code': 'X'}, options=options))

    def test_unbound_variable_raises_an_error(self):
        parsed = jmespath.compile('$missing')
        with self.assertRaises(exceptions.UnknownVariableError):
            parsed.search(None)


class TestRulePackage(unittest.TestCase):
    def setUp(self):
        self.worker = jmespath.compile('&(normalize(code) == $zone)')
        self.primary = self.worker.bind(
            zone='华"北', function_config='warehouse')
        self.backup = self.worker.bind(
            zone='华南', function_config='warehouse')
        self.rule = jmespath.compile(
            '&{primary: (map($primary, [@]) | [0]), '
            'backup: (map($backup, [@]) | [0]), '
            'routed: normalize(code) == $zone}').bind(
                primary=self.primary,
                backup=self.backup,
                zone='冷区',
                function_config='supplier')
        self.rows = [{'code': 'X-7', 'zone': '常温'}]

    def _options(self, warehouse, supplier):
        return Options(function_configs={
            'warehouse': NormalizeFunctions(warehouse),
            'supplier': NormalizeFunctions(supplier),
        })

    def test_package_round_trips_through_json(self):
        encoded = json.dumps(self.rule)
        loaded = jmespath.loads(encoded)
        self.assertEqual(loaded.expression, self.rule.expression)
        self.assertIsInstance(loaded.parameters['primary'], rules.RulePackage)
        self.assertIsInstance(loaded.parameters['backup'], rules.RulePackage)
        self.assertEqual(
            loaded.parameters['primary'].parameters, {'zone': '华"北'})
        self.assertEqual(
            loaded.parameters['backup'].parameters, {'zone': '华南'})
        self.assertEqual(
            loaded.parameters['primary'].function_config, 'warehouse')
        self.assertEqual(loaded.function_config, 'supplier')
        self.assertEqual(json.loads(encoded), json.loads(loaded.to_json()))

    def test_loaded_rule_runs_with_worker_configurations(self):
        loaded = jmespath.loads(self.rule.to_json())
        query = jmespath.compile('map(rule, rows)')

        first = query.search(
            {'rule': loaded, 'rows': self.rows},
            options=self._options('华"北', '冷区'))
        self.assertEqual(
            first, [{'primary': True, 'backup': False, 'routed': True}])

        second = query.search(
            {'rule': loaded, 'rows': self.rows},
            options=self._options('华南', '常温'))
        self.assertEqual(
            second, [{'primary': False, 'backup': True, 'routed': False}])

        again = query.search(
            {'rule': loaded, 'rows': self.rows},
            options=self._options('华"北', '冷区'))
        self.assertEqual(again, first)

    def test_missing_function_config_reports_the_identifier(self):
        loaded = jmespath.loads(self.rule.to_json())
        query = jmespath.compile('map(rule, rows)')
        options = Options(function_configs={
            'supplier': NormalizeFunctions('常温')})
        with self.assertRaises(exceptions.MissingFunctionConfigError) as cm:
            query.search({'rule': loaded, 'rows': self.rows},
                         options=options)
        self.assertEqual(cm.exception.function_config, 'warehouse')

        options.function_configs['warehouse'] = NormalizeFunctions('华"北')
        self.assertEqual(
            query.search({'rule': loaded, 'rows': self.rows},
                         options=options),
            [{'primary': True, 'backup': False, 'routed': False}])

    def test_package_is_the_outer_expression_reference(self):
        self.assertIs(self.rule.rule, self.rule)
        result = self.rule.search(
            self.rows[0], options=self._options('华"北', '冷区'))
        self.assertEqual(
            result, {'primary': True, 'backup': False, 'routed': True})
        # ``rule`` contains no data; fields are read from the current row.
        result = self.rule.search(
            self.rows[0], options=self._options('华"北', '常温'))
        self.assertFalse(result['routed'])

    def test_existing_compile_search_and_options_still_work(self):
        self.assertEqual(
            jmespath.search('foo.bar', {'foo': {'bar': 'baz'}}), 'baz')
        self.assertEqual(
            jmespath.compile('foo.bar').search(
                {'foo': {'bar': 'other'}}), 'other')
        self.assertEqual(
            jmespath.search('length(`[1, 2]`)', {}), 2)
        self.assertEqual(
            jmespath.search(
                'map(&value, rows)',
                {'value': 'x', 'rows': [1, 2]}), [None, None])


if __name__ == '__main__':
    unittest.main()
