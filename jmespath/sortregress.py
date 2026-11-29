"""Differential regression harness for manifest sort-key configurations.

The harness is local and dependency free.  Given a seed and a size it
deterministically draws configurations and record batches, renders a
single-record key expression and a whole-batch ``sort_by`` expression for
each configuration, and checks two entry points:

* immediate: ``jmespath.search(expression, data)``
* compiled: ``jmespath.compile(expression).search(data)``

Both are compared with results derived independently from the configuration
and raw records by :mod:`jmespath.sortkey`.  Nothing in that oracle uses the
JMESPath parser, AST, visitor, or search APIs.

Every report records, separately for both stages and both entry points:

* whether each generated expression parses,
* the exact key value and JMESPath type read from every row,
* the batch sort result or the sort-stage type error,
* the first failing stage and category.

Differences are saved as replayable artifacts.  The reducer removes records
and optional fields that the key expression does not use, but only while the
same entry point still fails in the same stage and category.

Usage::

    python -m jmespath.sortregress --seed 7 --size 25
    python -m jmespath.sortregress --seed 7 --size 25 --out failures
    python -m jmespath.sortregress --replay failures/failure-0003-7.json
"""

import argparse
import copy
import json
import os
import sys

import jmespath
from jmespath import exceptions
from jmespath import sortkey


SCHEMA_VERSION = 2

ENTRIES = ('immediate', 'compiled')
STAGE_ORDER = {'key': 0, 'sort': 1}
DEFAULT_OUT = 'sortregress-failures'


def classify_exception(exc):
    if isinstance(exc, exceptions.JMESPathTypeError):
        return 'type'
    if isinstance(exc, exceptions.ParseError):
        return 'parse'
    if isinstance(exc, exceptions.UnknownFunctionError):
        return 'unknown_function'
    if isinstance(exc, exceptions.ArityError):
        return 'arity'
    if isinstance(exc, (TypeError, ValueError, KeyError, IndexError)):
        return 'python_' + type(exc).__name__.lower()
    return 'unexpected_' + type(exc).__name__.lower()


def _error_record(exc):
    record = {'error': classify_exception(exc),
              'exception': type(exc).__name__,
              'message': str(exc)}
    if isinstance(exc, exceptions.JMESPathTypeError):
        record['actual_type'] = exc.actual_type
        record['expected_types'] = list(exc.expected_types)
        record['value'] = exc.current_value
    if isinstance(exc, exceptions.ParseError):
        record['position'] = getattr(exc, 'lex_position', None)
        record['token_type'] = getattr(exc, 'token_type', None)
    return record


def run_entry(entry, expression, data, cache=None):
    """Run one entry point and return a JSON-serialisable outcome."""
    try:
        if entry == 'immediate':
            value = jmespath.search(expression, data)
        elif entry == 'compiled':
            parsed = (cache or {}).get(expression)
            if parsed is None:
                parsed = jmespath.compile(expression)
                if cache is not None:
                    cache[expression] = parsed
            value = parsed.search(data)
        else:
            raise ValueError('unknown entry point %r' % (entry,))
    except Exception as exc:  # noqa: BLE001 - failures are data
        outcome = {'status': 'error'}
        outcome.update(_error_record(exc))
        return outcome
    return {'status': 'ok', 'value': value}


def compile_status(expression):
    """Record only whether an expression parses; no record is evaluated."""
    try:
        jmespath.compile(expression)
    except Exception as exc:  # noqa: BLE001 - failures are data
        outcome = {'status': 'error'}
        outcome.update(_error_record(exc))
        return outcome
    return {'status': 'ok'}


def _normalize_json(value):
    return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _value_equal(left, right):
    return _normalize_json(left) == _normalize_json(right)


def diff_paths(left, right, path='$', out=None, limit=25):
    if out is None:
        out = []
    if len(out) >= limit:
        return out
    if type(left) is not type(right):
        out.append({'path': path, 'expected': left, 'actual': right})
        return out
    if isinstance(left, dict):
        for key in sorted(set(left) | set(right)):
            if key not in left:
                out.append({'path': '%s.%s' % (path, key),
                            'expected': '<missing>', 'actual': right[key]})
            elif key not in right:
                out.append({'path': '%s.%s' % (path, key),
                            'expected': left[key], 'actual': '<missing>'})
            else:
                diff_paths(left[key], right[key], '%s.%s' % (path, key),
                           out, limit)
    elif isinstance(left, list):
        for index in range(max(len(left), len(right))):
            if index >= len(left):
                out.append({'path': '%s[%d]' % (path, index),
                            'expected': '<missing>', 'actual': right[index]})
            elif index >= len(right):
                out.append({'path': '%s[%d]' % (path, index),
                            'expected': left[index], 'actual': '<missing>'})
            else:
                diff_paths(left[index], right[index],
                           '%s[%d]' % (path, index), out, limit)
    elif left != right:
        out.append({'path': path, 'expected': left, 'actual': right})
    return out


def _type_category(outcome):
    if outcome['status'] != 'error':
        return None
    if outcome['error'] == 'type':
        # The category is the first-key type the batch is validated
        # against, so a string batch and a number batch stay distinct even
        # when the offending row type is the same.
        expected = outcome.get('expected_types') or ['unknown']
        return 'type:' + '|'.join(expected)
    return outcome['error']


def _finding(entry, stage, category, expression, expected, actual,
             row=None, diff=None):
    finding = {
        'entry': entry,
        'stage': stage,
        'category': category,
        'expression': expression,
        'expected': expected,
        'actual': actual,
    }
    if row is not None:
        finding['row'] = row
    if diff:
        finding['diff'] = diff
    return finding


def _error_matches(expected, actual):
    if actual['status'] != 'error' or actual.get('error') != 'type':
        return False
    if not _value_equal(expected.get('value'), actual.get('value')):
        return False
    if expected.get('value_type') != actual.get('actual_type'):
        return False
    expected_types = list(expected.get('expected_types', []))
    actual_types = list(actual.get('expected_types', []))
    return sorted(expected_types) == sorted(actual_types)


class Case(object):
    def __init__(self, index, config, records, seed, size, note=None):
        self.index = index
        self.config = config
        self.records = records
        self.seed = seed
        self.size = size
        self.note = note
        self.key_expression = sortkey.render_key_expression(config)
        self.batch_expression = sortkey.render_batch_expression(config)

    def identity(self):
        return {
            'seed': self.seed,
            'size': self.size,
            'index': self.index,
            'note': self.note,
        }


def analyze_case(case):
    """Compare both entry points with independent expectations.

    The returned report is the single source of truth used by the CLI,
    replay, and the reducer.
    """
    oracle_rows = [sortkey.oracle_row(case.config, record)
                   for record in case.records]
    oracle_batch = sortkey.oracle_batch(case.config, case.records)

    findings = []
    expressions = {
        'key': {
            'expression': case.key_expression,
            'parse': {'immediate': compile_status(case.key_expression),
                      'compiled': compile_status(case.key_expression)},
        },
        'sort': {
            'expression': case.batch_expression,
            'parse': {'immediate': compile_status(case.batch_expression),
                      'compiled': compile_status(case.batch_expression)},
        },
    }

    rows = []
    for index, record in enumerate(case.records):
        expected = oracle_rows[index]
        row = {
            'index': index,
            'record': record,
            'expected': {'value': expected['value'],
                         'type': expected['type']},
            'entries': {},
        }
        for entry in ENTRIES:
            outcome = run_entry(entry, case.key_expression, record)
            row['entries'][entry] = outcome
            if outcome['status'] == 'ok':
                actual_type = sortkey.jmespath_type(outcome['value'])
                row['entries'][entry]['type'] = actual_type
                if not _value_equal(outcome['value'], expected['value']):
                    findings.append(_finding(
                        entry, 'key', 'row_value_mismatch',
                        case.key_expression, expected['value'],
                        outcome['value'], row=index,
                        diff=diff_paths(expected['value'],
                                        outcome['value'])))
                elif actual_type != expected['type']:
                    findings.append(_finding(
                        entry, 'key', 'row_type_mismatch',
                        case.key_expression,
                        {'value': expected['value'],
                         'type': expected['type']},
                        {'value': outcome['value'], 'type': actual_type},
                        row=index))
            else:
                findings.append(_finding(
                    entry, 'key', _type_category(outcome),
                    case.key_expression,
                    {'value': expected['value'], 'type': expected['type']},
                    outcome, row=index))
        rows.append(row)

    sort = {
        'expression': case.batch_expression,
        'expected': _public_oracle_batch(oracle_batch),
        'entries': {},
    }
    for entry in ENTRIES:
        outcome = run_entry(entry, case.batch_expression, case.records)
        sort['entries'][entry] = outcome
        findings.extend(_compare_sort(
            entry, case, oracle_batch, outcome))

    findings.sort(key=lambda finding: (
        STAGE_ORDER.get(finding['stage'], 9),
        ENTRIES.index(finding['entry']),
        finding.get('row', -1),
    ))
    first_failure = findings[0] if findings else None

    return {
        'schema_version': SCHEMA_VERSION,
        'case': case.identity(),
        'config': {'status': 'ok', 'value': case.config},
        'expressions': expressions,
        'key': {'rows': rows},
        'sort': sort,
        'findings': findings,
        'first_failure': first_failure,
        'ok': not findings,
    }


def _public_oracle_batch(oracle_batch):
    public = {
        'status': oracle_batch['status'],
        'keys': oracle_batch['keys'],
        'key_types': oracle_batch['key_types'],
    }
    if oracle_batch['status'] == 'ok':
        public['result'] = oracle_batch['result']
        public['order'] = oracle_batch['order']
    else:
        public['error'] = oracle_batch['error']
        public['category'] = oracle_batch['category']
    return public


def _compare_sort(entry, case, oracle_batch, outcome):
    findings = []
    if oracle_batch['status'] == 'ok':
        if outcome['status'] == 'ok':
            if not _value_equal(outcome['value'],
                                oracle_batch['result']):
                findings.append(_finding(
                    entry, 'sort', 'batch_value_mismatch',
                    case.batch_expression, oracle_batch['result'],
                    outcome['value'],
                    diff=diff_paths(oracle_batch['result'],
                                    outcome['value'])))
        else:
            findings.append(_finding(
                entry, 'sort', _type_category(outcome),
                case.batch_expression, {'status': 'ok',
                                        'result': oracle_batch['result']},
                outcome))
    else:
        expected_error = oracle_batch['error']
        if outcome['status'] == 'ok':
            findings.append(_finding(
                entry, 'sort', 'missing_error', case.batch_expression,
                expected_error, outcome['value']))
        elif not _error_matches(expected_error, outcome):
            findings.append(_finding(
                entry, 'sort', _type_category(outcome),
                case.batch_expression, expected_error, outcome))
    return findings


def finding_signature(finding):
    """The invariant a reduced case must keep violating."""
    if finding is None:
        return None
    return {
        'entry': finding.get('entry'),
        'stage': finding.get('stage'),
        'category': finding.get('category'),
    }


def matching_finding(report, target):
    signature = finding_signature(target)
    for finding in report['findings']:
        if finding_signature(finding) == signature:
            return finding
    return None


def case_artifact(case, target, report=None, minimal=None):
    if report is None:
        report = analyze_case(case)
    target = matching_finding(report, target) or target
    return {
        'schema_version': SCHEMA_VERSION,
        'seed': case.seed,
        'size': case.size,
        'index': case.index,
        'note': case.note,
        'target': target,
        'minimal': minimal,
        'config': case.config,
        'records': case.records,
        'expressions': {
            'key': case.key_expression,
            'batch': case.batch_expression,
        },
        'report': report,
    }


def load_artifact(path):
    with open(path, 'r', encoding='utf-8') as handle:
        return json.load(handle)


def replay_artifact(record):
    case = Case(
        index=record.get('index', 0),
        config=record['config'],
        records=record['records'],
        seed=record.get('seed'),
        size=record.get('size'),
        note=record.get('note'),
    )
    report = analyze_case(case)
    target = record.get('target')
    reproduced = target is None or matching_finding(report, target) is not None
    return case, report, reproduced


def _list_field_paths(value, prefix=()):
    paths = []
    if isinstance(value, dict):
        for key, child in value.items():
            paths.append(prefix + (key,))
            paths.extend(_list_field_paths(child, prefix + (key,)))
    elif isinstance(value, list):
        for child in value:
            paths.extend(_list_field_paths(child, prefix))
    return paths


def _delete_path(value, path):
    if not path:
        return False
    head = path[0]
    rest = path[1:]
    if isinstance(value, dict):
        if head not in value:
            return False
        if not rest:
            del value[head]
            return True
        return _delete_path(value[head], rest)
    if isinstance(value, list):
        changed = False
        for item in value:
            if _delete_path(item, path):
                changed = True
        return changed
    return False


def _remove_record(case, index):
    records = [copy.deepcopy(record)
               for position, record in enumerate(case.records)
               if position != index]
    return Case(case.index, copy.deepcopy(case.config), records,
                case.seed, case.size, note=case.note)


def _remove_field_path(case, path):
    records = copy.deepcopy(case.records)
    changed = False
    for record in records:
        if _delete_path(record, path):
            changed = True
    if not changed:
        return None
    return Case(case.index, copy.deepcopy(case.config), records,
                case.seed, case.size, note=case.note)


def removable_candidates(case, target):
    """Yield reduced cases that still reproduce the target finding.

    This is used both by :func:`shrink` and as the fixed-point check that
    certifies a reduced case no longer has any removable record or unused
    optional field.
    """
    used_fields = sortkey.referenced_fields(case.config)
    for index in range(len(case.records)):
        candidate = _remove_record(case, index)
        finding = matching_finding(analyze_case(candidate), target)
        if finding is not None:
            yield candidate, finding, {'kind': 'record', 'index': index}

    paths = set()
    for record in case.records:
        paths.update(_list_field_paths(record))
    for path in sorted(paths, key=lambda item: (len(item), item)):
        if path[-1] in used_fields:
            continue
        candidate = _remove_field_path(case, path)
        if candidate is None:
            continue
        finding = matching_finding(analyze_case(candidate), target)
        if finding is not None:
            yield candidate, finding, {'kind': 'field', 'path': path}


def shrink(case, target, max_steps=1000):
    """Greedily reduce a failing case while preserving stage and category."""
    current = case
    current_target = target
    reductions = []
    steps = 0
    while steps < max_steps:
        candidate = next(removable_candidates(current, current_target), None)
        if candidate is None:
            break
        current, current_target, reduction = candidate
        reductions.append(reduction)
        steps += 1
    return current, current_target, reductions


def is_minimal(case, target):
    """True when no record or unused optional field can be removed."""
    return next(removable_candidates(case, target), None) is None


def save_json(path, payload):
    directory = os.path.dirname(os.path.abspath(path))
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2,
                  sort_keys=True)
        handle.write('\n')


def artifact_path(out, case):
    return os.path.join(out, 'failure-%04d-seed%s-size%s.json' % (
        case.index, case.seed, case.size))


def explore(seed, size, out=DEFAULT_OUT, shrink_failures=True,
            verbose=False):
    from jmespath import sortgen

    summary = {
        'schema_version': SCHEMA_VERSION,
        'seed': seed,
        'size': size,
        'cases': 0,
        'failures': [],
        'artifacts': [],
        'converged': True,
    }
    for case in sortgen.generate_cases(seed, size):
        summary['cases'] += 1
        report = analyze_case(case)
        if report['ok']:
            if verbose:
                sys.stdout.write('.')
                sys.stdout.flush()
            continue
        target = report['first_failure']
        reductions = []
        final_case = case
        final_report = report
        if shrink_failures:
            final_case, target, reductions = shrink(case, target)
            final_report = analyze_case(final_case)
            target = matching_finding(final_report, target) or target
        minimal = is_minimal(final_case, target)
        summary['converged'] = summary['converged'] and minimal
        summary['failures'].append({
            'index': case.index,
            'target': target,
            'reductions': reductions,
            'minimal': minimal,
        })
        if out:
            payload = case_artifact(final_case, target, final_report,
                                    minimal=minimal)
            path = artifact_path(out, final_case)
            save_json(path, payload)
            summary['artifacts'].append(path)
            _, replayed, reproduced = replay_artifact(payload)
            if not reproduced:
                payload['replay'] = {
                    'reproduced': False,
                    'first_failure': replayed['first_failure'],
                }
                save_json(path, payload)
                summary['converged'] = False
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Differential sort-key regression harness.')
    parser.add_argument('--seed', type=int, default=0,
                        help='Deterministic generation seed.')
    parser.add_argument('--size', type=int, default=25,
                        help='Number of configurations to generate.')
    parser.add_argument('--out', default=DEFAULT_OUT,
                        help='Directory for replayable failure artifacts.')
    parser.add_argument('--no-artifacts', action='store_true',
                        help='Do not write failure artifacts.')
    parser.add_argument('--replay', default=None,
                        help='Replay one saved failure artifact.')
    parser.add_argument('--no-shrink', action='store_true',
                        help='Do not reduce failing inputs.')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args(argv)

    if args.replay:
        record = load_artifact(args.replay)
        case, report, reproduced = replay_artifact(record)
        sys.stdout.write(json.dumps({
            'reproduced': reproduced,
            'target': record.get('target'),
            'first_failure': report['first_failure'],
            'findings': report['findings'],
            'records': case.records,
            'expressions': {
                'key': case.key_expression,
                'batch': case.batch_expression,
            },
        }, indent=2, sort_keys=True) + '\n')
        return 0 if reproduced else 1

    out = None if args.no_artifacts else args.out
    summary = explore(seed=args.seed, size=args.size, out=out,
                      shrink_failures=not args.no_shrink,
                      verbose=args.verbose)
    sys.stdout.write(json.dumps(summary, indent=2, sort_keys=True) + '\n')
    return 0 if not summary['failures'] else 2


if __name__ == '__main__':
    sys.exit(main())
