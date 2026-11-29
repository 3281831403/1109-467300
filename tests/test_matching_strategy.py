import re

import pytest

import fastjsonschema
from fastjsonschema import (
    JsonSchemaDefinitionException,
    JsonSchemaPatternAborted,
    JsonSchemaSearchBudgetExceeded,
    JsonSchemaUnsupportedPatternError,
    MatchingStrategy,
    SearchResult,
    compile,
    compile_to_code,
    validate,
)


ROW_SCHEMA = {
    '$schema': 'http://json-schema.org/draft-07/schema',
    'type': 'object',
    'properties': {
        'rows': {
            'type': 'array',
            'items': {'$ref': '#/definitions/row'},
        },
    },
    'definitions': {
        'row': {
            'type': 'object',
            'patternProperties': {
                '^metric_': {
                    'anyOf': [
                        {'type': 'string', 'pattern': '^Q[0-9]+$'},
                        {'const': 'manual'},
                    ],
                },
            },
        },
    },
}


def batch(*values):
    return {'rows': [{'metric_a': value} for value in values]}


def test_example_batch_aborts_before_fourth_search():
    validator = compile(ROW_SCHEMA, strategy='re', max_searches=3)
    with pytest.raises(JsonSchemaSearchBudgetExceeded) as exc_info:
        validator(batch('manual', 'manual'))

    aborted = exc_info.value
    assert aborted.name == 'data.rows[1].metric_a'
    assert aborted.rule == 'pattern'
    assert aborted.pattern == '^Q[0-9]+$'
    # The abort must not be mistaken for a plain non-match.
    assert not isinstance(aborted, fastjsonschema.JsonSchemaValueException)


def test_example_batch_passes_with_four_searches():
    validator = compile(ROW_SCHEMA, strategy='re', max_searches=4)
    data = batch('manual', 'manual')
    assert validator(data) == data


def test_single_row_passes_with_three_searches():
    validator = compile(ROW_SCHEMA, strategy='re', max_searches=3)
    data = batch('manual')
    assert validator(data) == data


def test_budget_starts_fresh_for_every_external_call():
    validator = compile(ROW_SCHEMA, strategy='re', max_searches=3)
    with pytest.raises(JsonSchemaSearchBudgetExceeded):
        validator(batch('manual', 'manual'))
    # A retry after an aborted batch starts again with the full allowance.
    assert validator(batch('manual')) == batch('manual')
    with pytest.raises(JsonSchemaSearchBudgetExceeded):
        validator(batch('manual', 'manual'))


def test_concurrent_batches_do_not_share_a_budget():
    import threading

    validator = compile(ROW_SCHEMA, strategy='re', max_searches=2)
    results = []

    def run():
        try:
            results.append(validator(batch('manual')))
        except Exception as error:  # pragma: no cover - asserted below
            results.append(error)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results == [batch('manual'), batch('manual')]


def test_no_strategy_keeps_existing_matching_behaviour():
    # Two rows with a value that only the fallback rule accepts still pass, and
    # no budget error can occur because no strategy was selected.
    validator = compile(ROW_SCHEMA)
    data = batch('manual', 'manual')
    assert validator(data) == data


def test_value_pattern_falls_back_after_ordinary_mismatch():
    # 'Q123' matches the value pattern directly; 'manual' uses the fallback.
    validator = compile(ROW_SCHEMA, strategy='re', max_searches=4)
    assert validator(batch('Q123', 'manual')) == batch('Q123', 'manual')


def test_strategy_is_inspectable_on_compiled_validator():
    validator = compile(ROW_SCHEMA, strategy='re', max_searches=3)
    assert validator.strategy.name == 're'
    assert validator.strategy_name == 're'
    assert validator.max_searches == 3


def test_generated_code_exposes_strategy_and_applies_the_same_limits(tmp_path, monkeypatch):
    code = compile_to_code(ROW_SCHEMA, strategy='re', max_searches=3)
    namespace = {}
    exec(code, namespace)

    assert namespace['STRATEGY_NAME'] == 're'
    assert namespace['MAX_SEARCHES'] == 3
    assert namespace['MATCH_STRATEGY'].name == 're'

    run = namespace['validate']
    with pytest.raises(JsonSchemaSearchBudgetExceeded) as exc_info:
        run(batch('manual', 'manual'))
    assert exc_info.value.name == 'data.rows[1].metric_a'
    assert exc_info.value.rule == 'pattern'

    assert run(batch('manual')) == batch('manual')

    namespace_four = {}
    exec(compile_to_code(ROW_SCHEMA, strategy='re', max_searches=4), namespace_four)
    assert namespace_four['validate'](batch('manual', 'manual')) == batch('manual', 'manual')


def test_generated_module_imported_from_file(tmp_path, monkeypatch):
    (tmp_path / 'schema_strategy.py').write_text(
        compile_to_code(ROW_SCHEMA, strategy='re', max_searches=3), encoding='utf-8',
    )
    with monkeypatch.context() as m:
        m.syspath_prepend(tmp_path)
        from schema_strategy import validate as exported_validate

    with pytest.raises(JsonSchemaSearchBudgetExceeded):
        exported_validate(batch('manual', 'manual'))


class AbortingStrategy(MatchingStrategy):
    """Aborts the value search whose text starts with 'manual'."""

    name = 'abort-manual'

    def compile(self, pattern, rule):
        return re.compile(pattern)

    def match(self, compiled, text, definition=None):
        if text.startswith('manual'):
            return SearchResult(matched=False, aborted=True, aborted_message='manual needs review')
        return bool(compiled.search(text))


class RaisingStrategy(MatchingStrategy):
    name = 'raise-manual'

    def compile(self, pattern, rule):
        return re.compile(pattern)

    def match(self, compiled, text, definition=None):
        if text.startswith('manual'):
            raise JsonSchemaPatternAborted('blocked by policy')
        return bool(compiled.search(text))


@pytest.mark.parametrize('strategy', [AbortingStrategy(), RaisingStrategy()])
def test_aborted_search_is_reported_even_when_a_fallback_could_accept(strategy):
    validator = compile(ROW_SCHEMA, strategy=strategy, max_searches=100)
    with pytest.raises(JsonSchemaPatternAborted) as exc_info:
        validator(batch('manual'))

    aborted = exc_info.value
    assert aborted.name == 'data.rows[0].metric_a'
    assert aborted.rule == 'pattern'
    assert aborted.pattern == '^Q[0-9]+$'


def test_unsupported_pattern_reports_its_rule_location():
    schema = {
        '$schema': 'http://json-schema.org/draft-07/schema',
        'type': 'object',
        'properties': {
            'rows': {'type': 'array', 'items': {'$ref': '#/definitions/row'}},
        },
        'definitions': {
            'row': {
                'type': 'object',
                'patternProperties': {
                    '^metric_': {
                        'anyOf': [
                            {'type': 'string', 'pattern': '^(?=Q)[0-9]+$'},
                            {'const': 'manual'},
                        ],
                    },
                },
            },
        },
    }
    with pytest.raises(JsonSchemaUnsupportedPatternError) as exc_info:
        compile(schema, strategy='safe-regex')

    error = exc_info.value
    assert error.where == '#/definitions/row/patternProperties/^metric_/anyOf/0/pattern'
    assert error.rule == 'pattern'
    assert error.pattern == '^(?=Q)[0-9]+$'
    assert isinstance(error, JsonSchemaDefinitionException)


def test_unsupported_pattern_in_key_reports_pattern_properties_location():
    schema = {'type': 'object', 'patternProperties': {'(?=x)': {'type': 'string'}}}
    with pytest.raises(JsonSchemaUnsupportedPatternError) as exc_info:
        compile(schema, strategy='safe-regex')
    assert exc_info.value.where == '#/patternProperties/(?=x)'
    assert exc_info.value.rule == 'patternProperties'


def test_safe_regex_accepts_a_contract_it_supports():
    validator = compile(ROW_SCHEMA, strategy='safe-regex')
    assert validator(batch('Q1', 'manual')) == batch('Q1', 'manual')


def test_literal_strategy_does_not_treat_patterns_as_regex():
    schema = {
        'type': 'object',
        'patternProperties': {'m.': {'type': 'string'}},
        'additionalProperties': False,
    }
    validator = compile(schema, strategy='literal')
    assert validator({'m.': 'x'}) == {'m.': 'x'}
    with pytest.raises(fastjsonschema.JsonSchemaValueException):
        validator({'mx': 'x'})


def test_pattern_dollar_does_not_match_trailing_newline_with_strategy():
    schema = {'type': 'string', 'pattern': '^[a-z]+$'}
    validator = compile(schema, strategy='re')
    assert validator('abc') == 'abc'
    with pytest.raises(fastjsonschema.JsonSchemaValueException):
        validator('abc\n')


def test_max_searches_requires_a_strategy():
    with pytest.raises(ValueError):
        compile(ROW_SCHEMA, max_searches=3)


def test_unknown_strategy_name_is_rejected():
    with pytest.raises(ValueError):
        compile(ROW_SCHEMA, strategy='no-such-strategy')


def test_validate_helper_forwards_strategy():
    with pytest.raises(JsonSchemaSearchBudgetExceeded):
        validate(ROW_SCHEMA, batch('manual', 'manual'), strategy='re', max_searches=3)


def test_compile_to_code_rejects_custom_strategy():
    with pytest.raises(JsonSchemaDefinitionException):
        compile_to_code(ROW_SCHEMA, strategy=AbortingStrategy())


def test_pattern_reached_through_remote_ref_is_registered():
    repo = {
        'sch://row': {
            'type': 'object',
            'patternProperties': {
                '^metric_': {
                    'anyOf': [
                        {'type': 'string', 'pattern': '^Q[0-9]+$'},
                        {'const': 'manual'},
                    ],
                },
            },
        },
    }
    schema = {
        'type': 'object',
        'properties': {
            'rows': {'type': 'array', 'items': {'$ref': 'sch://row'}},
        },
    }
    validator = compile(schema, strategy='re', max_searches=3, handlers={'sch': repo.__getitem__})
    with pytest.raises(JsonSchemaSearchBudgetExceeded) as exc_info:
        validator(batch('manual', 'manual'))
    assert exc_info.value.name == 'data.rows[1].metric_a'
