import json
import os

import pytest

import jmespath
from jmespath import sortgen
from jmespath import sortkey
from jmespath import sortregress


REFERENCE_PATH = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'extra', 'sortregress_reference.json')


def _reference_cases():
    with open(REFERENCE_PATH, encoding='utf-8') as handle:
        return json.load(handle)['cases']


def _raising_entry(expression, records):
    try:
        return {'status': 'ok', 'value': jmespath.search(expression,
                                                         records)}
    except Exception as exc:  # noqa: BLE001 - outcomes are data
        outcome = {'status': 'error'}
        outcome.update(sortregress._error_record(exc))
        return outcome


def _fabricated_case(records, config=None):
    config = config or {
        'key': 'not_null(scan."dock.code", backup.codes[0])'}
    return sortregress.Case(index=0, config=config, records=records,
                            seed=0, size=1)


def _install_faulty_entry(monkeypatch, stage, entry='immediate',
                          category='type:string', predicate=None):
    """Make one entry point disagree with the oracle at a chosen stage."""
    original = sortregress.run_entry

    def faulty(entry_name, expression, data, cache=None):
        is_batch = expression.startswith('sort_by(')
        if entry_name == entry and is_batch == (stage == 'sort'):
            if predicate is None or predicate(data, expression):
                return {'status': 'error', 'error': 'type',
                        'exception': 'JMESPathTypeError',
                        'message': 'injected fault',
                        'actual_type': category.split(':', 1)[-1],
                        'expected_types': [category.split(':', 1)[-1]],
                        'value': data}
        return original(entry_name, expression, data, cache)

    monkeypatch.setattr(sortregress, 'run_entry', faulty)


@pytest.mark.parametrize('case', _reference_cases(),
                         ids=[case['name'] for case in _reference_cases()])
def test_oracle_matches_delivery_semantics(case):
    result = sortkey.oracle_batch(case['key'], case['records'])
    assert result['keys'] == case['keys']
    assert result['key_types'] == case['key_types']
    if 'order' in case:
        assert result['status'] == 'ok'
        assert result['order'] == case['order']
        assert result['result'] == [case['records'][i]
                                    for i in case['order']]
    else:
        assert result['status'] == 'error'
        error = result['error']
        assert error['index'] == case['error_index']
        assert error['value_type'] == case['error_type']
        assert error['expected_types'] == case['expected_types']
        if 'error_value' in case:
            assert error['value'] == case['error_value']


@pytest.mark.parametrize('case', _reference_cases(),
                         ids=[case['name'] for case in _reference_cases()])
def test_jmespath_matches_delivery_semantics(case):
    config = {'name': case['name'], 'key': case['key']}
    batch = sortkey.render_batch_expression(config)
    row_expression = sortkey.render_key_expression(config)
    immediate = _raising_entry(batch, case['records'])
    compiled = sortregress.run_entry('compiled', batch, case['records'])
    assert immediate == compiled
    for record, value in zip(case['records'], case['keys']):
        assert jmespath.search(row_expression, record) == value
    oracle = sortkey.oracle_batch(config, case['records'])
    if oracle['status'] == 'ok':
        assert immediate == {'status': 'ok', 'value': oracle['result']}


def test_generation_is_repeatable():
    first = sortgen.generate(seed=11, size=40)
    second = sortgen.generate(seed=11, size=40)
    assert [case.config for case in first] == \
        [case.config for case in second]
    assert [case.records for case in first] == \
        [case.records for case in second]
    assert [case.key_expression for case in first] == \
        [case.key_expression for case in second]
    assert [case.batch_expression for case in first] == \
        [case.batch_expression for case in second]


def test_generation_size_is_exact():
    assert len(sortgen.generate(seed=3, size=0)) == 0
    assert len(sortgen.generate(seed=3, size=1)) == 1
    assert len(sortgen.generate(seed=3, size=17)) == 17


def test_curated_examples_are_present():
    cases = sortgen.generate(seed=0, size=11)
    assert cases[0].records == [
        {'scan': {'dock.code': 'N3'}},
        {'backup': {'codes': ['N3']}},
    ]
    assert sortkey.oracle_batch(cases[0].config,
                                cases[0].records)['order'] == [0, 1]
    assert cases[7].records == []
    assert sortkey.oracle_batch(cases[5].config,
                                cases[5].records)['order'] == [1, 0]
    assert sortkey.oracle_batch(cases[4].config,
                                cases[4].records)['error']['index'] == 1
    assert sortkey.oracle_batch(cases[8].config,
                                cases[8].records)['keys'] == ['M2', 'M1']
    assert sortkey.oracle_batch(cases[9].config,
                                cases[9].records)['keys'] == ['A2', 'A1']


def test_report_records_both_stages_and_entry_points():
    case = sortgen.generate(seed=0, size=3)[1]
    report = sortregress.analyze_case(case)
    assert set(report['key']['rows'][0]['entries']) == \
        {'immediate', 'compiled'}
    assert set(report['sort']['entries']) == {'immediate', 'compiled'}
    assert report['expressions']['key']['parse'] == {
        'immediate': {'status': 'ok'}, 'compiled': {'status': 'ok'}}
    assert report['expressions']['sort']['parse'] == {
        'immediate': {'status': 'ok'}, 'compiled': {'status': 'ok'}}
    assert [row['expected']['type'] for row in report['key']['rows']] == \
        report['sort']['expected']['key_types']
    assert report['ok'] is True


def test_report_keeps_exact_keys_and_stage_error():
    case = sortgen.generate(seed=0, size=3)[1]
    report = sortregress.analyze_case(case)
    assert report['key']['rows'][2]['expected'] == {
        'value': 7, 'type': 'number'}
    assert report['sort']['expected']['status'] == 'error'
    error = report['sort']['expected']['error']
    assert error['index'] == 2
    assert error['value'] == 7
    assert error['value_type'] == 'number'
    assert error['expected_types'] == ['string']


def test_empty_batch_is_accepted():
    case = _fabricated_case([])
    report = sortregress.analyze_case(case)
    assert report['ok']
    assert report['sort']['expected'] == {
        'status': 'ok', 'keys': [], 'key_types': [], 'result': [],
        'order': []}


def test_missing_first_key_is_reported_at_sort_stage(monkeypatch):
    case = _fabricated_case([
        {'scan': {'other': 'N3'}},
        {'scan': {'dock.code': 'N3'}},
    ])
    report = sortregress.analyze_case(case)
    assert report['key']['rows'][0]['entries']['immediate'] == {
        'status': 'ok', 'value': None, 'type': 'null'}
    # Make the library silently return keys for this unsupported batch;
    # only the sort stage can detect it.
    original = sortregress.run_entry

    def wrong_batch(entry, expression, data, cache=None):
        if expression.startswith('sort_by('):
            return {'status': 'ok', 'value': data}
        return original(entry, expression, data, cache)

    monkeypatch.setattr(sortregress, 'run_entry', wrong_batch)
    report = sortregress.analyze_case(case)
    first = report['first_failure']
    assert first['stage'] == 'sort'
    assert first['category'] == 'missing_error'
    assert first['entry'] == 'immediate'


def test_parse_failure_is_recorded_separately(monkeypatch):
    case = _fabricated_case([{'scan': {'dock.code': 'N3'}}])
    original = sortregress.compile_status

    def faulty(expression):
        if 'dock.code' in expression:
            return {'status': 'error', 'error': 'parse',
                    'exception': 'ParseError', 'message': 'injected',
                    'position': 0, 'token_type': 'EOF'}
        return original(expression)

    monkeypatch.setattr(sortregress, 'compile_status', faulty)
    report = sortregress.analyze_case(case)
    assert report['expressions']['key']['parse']['immediate']['error'] == \
        'parse'
    assert report['expressions']['sort']['parse']['compiled']['error'] == \
        'parse'


def test_key_stage_finding_precedes_sort_stage(monkeypatch):
    case = _fabricated_case([{'scan': {'dock.code': 'N3'}},
                             {'scan': {'dock.code': 7}}])

    def faulty(entry, expression, data, cache=None):
        if entry == 'compiled' and expression.startswith('sort_by('):
            return {'status': 'error', 'error': 'type',
                    'actual_type': 'string', 'expected_types': ['string'],
                    'value': data}
        if entry == 'immediate' and not expression.startswith('sort_by('):
            if data.get('scan', {}).get('dock.code') == 7:
                return {'status': 'error', 'error': 'type',
                        'actual_type': 'number',
                        'expected_types': ['string'], 'value': 7}
        return sortregress.run_entry.__wrapped__(entry, expression, data,
                                                 cache) \
            if hasattr(sortregress.run_entry, '__wrapped__') else \
            _original(entry, expression, data, cache)

    _original = sortregress.run_entry
    monkeypatch.setattr(sortregress, 'run_entry', faulty)
    report = sortregress.analyze_case(case)
    assert report['first_failure']['stage'] == 'key'
    assert report['first_failure']['row'] == 1


def test_entry_disagreement_is_detected(monkeypatch):
    case = _fabricated_case([{'scan': {'dock.code': 'N3'}},
                             {'scan': {'dock.code': 'N2'}}])
    original = sortregress.run_entry

    def faulty(entry, expression, data, cache=None):
        outcome = original(entry, expression, data, cache)
        if entry == 'compiled' and expression.startswith('sort_by('):
            if outcome['status'] == 'ok':
                return {'status': 'ok', 'value': list(
                    reversed(outcome['value']))}
        return outcome

    monkeypatch.setattr(sortregress, 'run_entry', faulty)
    report = sortregress.analyze_case(case)
    stages = {(finding['entry'], finding['stage'],
               finding['category']) for finding in report['findings']}
    assert ('compiled', 'sort', 'batch_value_mismatch') in stages
    assert report['ok'] is False


def test_replay_artifact_reproduces_target(tmp_path, monkeypatch):
    case = _fabricated_case([{'scan': {'dock.code': 'N3'}},
                             {'scan': {'dock.code': 7}}],
                            config={'key': 'scan."dock.code"'})
    _install_faulty_entry(monkeypatch, stage='sort',
                          category='type:string')
    report = sortregress.analyze_case(case)
    target = report['first_failure']
    artifact = sortregress.case_artifact(case, target, report)
    path = tmp_path / 'artifact.json'
    sortregress.save_json(str(path), artifact)
    loaded = sortregress.load_artifact(str(path))
    replayed_case, replayed, reproduced = \
        sortregress.replay_artifact(loaded)
    assert replayed_case.records == case.records
    assert replayed_case.key_expression == case.key_expression
    assert reproduced
    assert replayed['first_failure']['category'] == 'type:string'
    assert replayed['first_failure']['stage'] == 'sort'


def test_replay_detects_when_fault_is_gone(tmp_path, monkeypatch):
    case = _fabricated_case([{'scan': {'dock.code': 'N3'}},
                             {'scan': {'dock.code': 7}}],
                            config={'key': 'scan."dock.code"'})
    _install_faulty_entry(monkeypatch, stage='sort')
    report = sortregress.analyze_case(case)
    artifact = sortregress.case_artifact(case, report['first_failure'],
                                         report)
    path = tmp_path / 'artifact.json'
    sortregress.save_json(str(path), artifact)
    monkeypatch.undo()
    loaded = sortregress.load_artifact(str(path))
    _, _, reproduced = sortregress.replay_artifact(loaded)
    assert not reproduced


def test_shrink_removes_records_and_unused_fields(monkeypatch):
    case = _fabricated_case([
        {'scan': {'dock.code': 'N3'}, 'carrier': 'ACME',
         'optional': {'deep': 'value'}},
        {'scan': {'dock.code': 7}, 'priority': 2},
        {'scan': {'dock.code': 8}},
    ], config={'key': 'scan."dock.code"'})
    _install_faulty_entry(monkeypatch, stage='sort',
                          category='type:string')
    report = sortregress.analyze_case(case)
    shrunk, kept, reductions = \
        sortregress.shrink(case, report['first_failure'])
    assert sortregress.finding_signature(kept) == \
        sortregress.finding_signature(report['first_failure'])
    remaining = [record for record in shrunk.records]
    assert len(remaining) < len(case.records)
    assert all('carrier' not in record and 'optional' not in record
               for record in remaining)
    assert sortregress.is_minimal(shrunk, kept)


def test_shrink_rejects_record_that_changes_category(monkeypatch):
    case = _fabricated_case([
        {'scan': {'dock.code': 'N3'}},
        {'scan': {'dock.code': 7}},
        {'scan': {'dock.code': False}},
    ], config={'key': 'scan."dock.code"'})
    original = sortregress.run_entry

    def changing_fault(entry, expression, data, cache=None):
        values = [row.get('scan', {}).get('dock.code') for row in data] \
            if isinstance(data, list) else []
        if expression.startswith('sort_by('):
            if 7 in values:
                return {'status': 'error', 'error': 'type',
                        'actual_type': 'boolean',
                        'expected_types': ['string'], 'value': 7}
            if False in values:
                return {'status': 'error', 'error': 'type',
                        'actual_type': 'boolean',
                        'expected_types': ['number'], 'value': False}
        return original(entry, expression, data, cache)

    monkeypatch.setattr(sortregress, 'run_entry', changing_fault)
    report = sortregress.analyze_case(case)
    target = report['first_failure']
    assert target['category'] == 'type:string'
    shrunk, kept, _ = sortregress.shrink(case, target)
    assert sortregress.finding_signature(kept) == \
        sortregress.finding_signature(target)
    assert any(record['scan']['dock.code'] == 7
               for record in shrunk.records)
    assert sortregress.is_minimal(shrunk, kept)


def test_shrink_preserves_stage_when_row_read_error_appears(monkeypatch):
    case = _fabricated_case([
        {'scan': {'dock.code': 'N3'}},
        {'scan': {'dock.code': 7}},
    ], config={'key': 'scan."dock.code"'})
    _install_faulty_entry(monkeypatch, stage='sort',
                          category='type:string')
    report = sortregress.analyze_case(case)
    target = report['first_failure']
    shrunk, kept, _ = sortregress.shrink(case, target)
    replayed = sortregress.analyze_case(shrunk)
    assert kept['stage'] == 'sort'
    assert sortregress.matching_finding(replayed, target) is not None
    assert sortregress.is_minimal(shrunk, kept)
