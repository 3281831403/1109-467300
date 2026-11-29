"""Regression tests for quote-level rejection attribution through glom error tracking.

Each order is processed by an outer ``glom`` call which invokes a cleaning
function.  That function runs an inner ``glom`` spec: the primary quote is
selected from the new record first (falling back to the old record), and the
mirror quote is tried only when the primary quote has no ``tax.rate``.

A rejection slip is deliberately built only after every order in the batch has
been processed, so deferred errors cannot borrow another order's or quote's
identity.
"""

from dataclasses import dataclass, field, replace

import pytest

from glom import Call, Coalesce, GlomError, Inspect, Path, PathAccessError, T, glom


TAX_PATH = Path('tax', 'rate')


@dataclass(frozen=True)
class Quote:
    quote_id: str
    tax: object = None

    def as_record(self):
        record = {'quote_id': self.quote_id}
        if self.tax is not None:
            record['tax'] = dict(self.tax)
        return record


@dataclass(frozen=True)
class OrderCase:
    order_id: str
    old: object = None
    new: object = None
    mirror: object = None

    def as_target(self):
        records = {}
        if self.new is not None:
            records['new'] = self.new.as_record()
        if self.old is not None:
            records['old'] = self.old.as_record()
        target = {'order_id': self.order_id, 'records': records}
        if self.mirror is not None:
            target['mirror'] = self.mirror.as_record()
        return target


@dataclass(frozen=True)
class Attempt:
    order_id: str
    candidate: str
    quote_id: str
    outcome: str
    value: object = None
    missing: object = None
    error: object = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class Reason:
    order_id: str
    candidate: str
    quote_id: object
    missing: object
    detail: str = ''

    @property
    def key(self):
        return (self.order_id, self.candidate, self.quote_id, self.missing)


@dataclass(frozen=True)
class Slip:
    order_id: str
    reasons: tuple


@dataclass
class Capture:
    order_id: str
    attempts: list
    error: object = None


@dataclass
class BatchRun:
    captures: dict
    results: dict
    slips: dict
    events: list


def _path_segment(exc):
    path = getattr(exc, 'path', None)
    part_idx = getattr(exc, 'part_idx', None)
    if path is None or part_idx is None:
        return None
    try:
        return path.values()[part_idx]
    except Exception:
        return None


def _error_line(exc):
    try:
        return exc.get_message()
    except Exception:
        return str(exc)


def _quote_rate(quote):
    if quote.tax is None:
        return 'missing', 'tax', None
    if 'rate' not in quote.tax:
        return 'missing', 'rate', None
    return 'ok', None, quote.tax['rate']


def _quote_spec(order_id, attempts):
    def primary(record):
        quote_id = record['quote_id']
        try:
            rate = glom(record, TAX_PATH)
        except PathAccessError as exc:
            attempts.append(Attempt(order_id, 'primary', quote_id, 'missing',
                                    missing=_path_segment(exc), error=exc))
            raise
        attempts.append(Attempt(order_id, 'primary', quote_id, 'ok', value=rate))
        return rate

    def mirror(record):
        quote_id = record['quote_id']
        try:
            rate = glom(record, TAX_PATH)
        except PathAccessError as exc:
            attempts.append(Attempt(order_id, 'mirror', quote_id, 'missing',
                                    missing=_path_segment(exc), error=exc))
            raise
        attempts.append(Attempt(order_id, 'mirror', quote_id, 'ok', value=rate))
        return rate

    return Coalesce((Coalesce('records.new', 'records.old'), primary),
                    ('mirror', mirror))


def _clean_order(order, attempts, *, echo, debug):
    spec = _quote_spec(order['order_id'], attempts)
    if echo:
        spec = Inspect(spec, echo=True, recursive=True)
    return glom(order, spec, glom_debug=debug)


def _run_batch(case, *, echo, debug):
    captures = {order_case.order_id: Capture(order_case.order_id, [])
                for order_case in case}
    results = {}
    events = []

    for order_case in case:
        capture = captures[order_case.order_id]
        events.append(('start', order_case.order_id))

        def clean(target, capture=capture):
            try:
                value = _clean_order(target, capture.attempts, echo=echo, debug=debug)
            except GlomError as exc:
                capture.error = exc
                events.append(('error', capture.order_id))
                raise
            events.append(('ok', capture.order_id))
            return value

        try:
            value = glom(order_case.as_target(), Call(clean, args=(T,)), glom_debug=debug)
            results[order_case.order_id] = ('ok', value)
        except GlomError as exc:
            results[order_case.order_id] = ('error', exc)

    events.append(('processed', tuple(order_case.order_id for order_case in case)))

    slips = {}
    for order_case in case:
        capture = captures[order_case.order_id]
        if capture.error is None:
            continue
        events.append(('reject', order_case.order_id))
        slips[order_case.order_id] = _build_slip(
            order_case.order_id, capture.error, capture.attempts)

    return BatchRun(captures, results, slips, events)


def _build_slip(order_id, exc, attempts):
    failed = [attempt for attempt in attempts if attempt.outcome == 'missing']
    skipped = list(getattr(exc, 'skipped', ()))
    if len(failed) != len(skipped):
        raise AssertionError(
            '%s: exception reports %d quote failures but the clean log has %d: %r vs %r'
            % (order_id, len(skipped), len(failed), skipped, failed))

    reasons = []
    for index, (attempt, failure) in enumerate(zip(failed, skipped)):
        segment = _path_segment(failure)
        if segment != attempt.missing:
            raise AssertionError(
                '%s %s (%s): exception failure #%d points at %r, but the clean log says %r'
                % (order_id, attempt.candidate, attempt.quote_id, index,
                   segment, attempt.missing))
        reasons.append(Reason(order_id, attempt.candidate, attempt.quote_id,
                              segment, detail=_error_line(failure)))
    return Slip(order_id, tuple(reasons))


def _expected_attempts(order_case):
    expected = []
    selected = order_case.new or order_case.old
    if selected is not None:
        outcome, missing, value = _quote_rate(selected)
        expected.append(('primary', selected.quote_id, outcome, missing, value))
        if outcome == 'ok':
            return expected

    if order_case.mirror is not None:
        outcome, missing, value = _quote_rate(order_case.mirror)
        expected.append(('mirror', order_case.mirror.quote_id, outcome, missing, value))
    return expected


def _expected_value(order_case):
    for _, _, outcome, _, value in _expected_attempts(order_case):
        if outcome == 'ok':
            return value
    raise AssertionError('%s was expected to be priced' % order_case.order_id)


def _expected_rejection_reasons(order_case):
    attempts = _expected_attempts(order_case)
    if any(outcome == 'ok' for _, _, outcome, _, _ in attempts):
        return ()
    return tuple(Reason(order_case.order_id, candidate, quote_id, missing)
                 for candidate, quote_id, outcome, missing, _
                 in attempts if outcome == 'missing')


def _format_key(reason):
    return None if reason is None else reason.key


def _assert_attempts(order_case, attempts):
    expected = _expected_attempts(order_case)
    actual = [(attempt.candidate, attempt.quote_id, attempt.outcome,
               attempt.missing, attempt.value)
              for attempt in attempts]
    if actual == expected:
        return
    for index in range(max(len(actual), len(expected))):
        expected_entry = expected[index] if index < len(expected) else None
        actual_entry = actual[index] if index < len(actual) else None
        if expected_entry != actual_entry:
            raise AssertionError(
                '%s: quote attempt #%d expected %r, got %r; all expected=%r, actual=%r'
                % (order_case.order_id, index, expected_entry, actual_entry,
                   expected, actual))


def _assert_slip(slip, expected, context=''):
    actual = list(slip.reasons)
    expected = list(expected)
    actual_keys = [reason.key for reason in actual]
    expected_keys = [reason.key for reason in expected]
    if actual_keys != expected_keys:
        for index in range(max(len(actual), len(expected))):
            actual_reason = actual[index] if index < len(actual) else None
            expected_reason = expected[index] if index < len(expected) else None
            if _format_key(actual_reason) != _format_key(expected_reason):
                label = actual_reason or expected_reason
                raise AssertionError(
                    '%s %s %s: expected rejection %r, got %r; expected sequence=%r, actual sequence=%r'
                    % (context, label.order_id, label.candidate,
                       _format_key(expected_reason), _format_key(actual_reason),
                       expected_keys, actual_keys))
    for reason in actual:
        if not reason.detail:
            raise AssertionError(
                '%s %s %s: rejection has no error line'
                % (context, reason.order_id, reason.candidate))


def _assert_failure_order(order_id, exc, attempts):
    failed = [attempt for attempt in attempts if attempt.outcome == 'missing']
    skipped = list(getattr(exc, 'skipped', ()))
    if len(failed) != len(skipped):
        raise AssertionError(
            '%s: exception reports %d failures, clean log has %d'
            % (order_id, len(skipped), len(failed)))
    for index, (attempt, failure) in enumerate(zip(failed, skipped)):
        segment = _path_segment(failure)
        if segment != attempt.missing:
            raise AssertionError(
                '%s %s (%s): exception failure #%d is %r, clean log says %r'
                % (order_id, attempt.candidate, attempt.quote_id, index,
                   segment, attempt.missing))


def _assert_batch(run, case):
    for order_case in case:
        capture = run.captures[order_case.order_id]
        _assert_attempts(order_case, capture.attempts)
        expected_reasons = _expected_rejection_reasons(order_case)
        result_kind, result_value = run.results[order_case.order_id]

        if not expected_reasons:
            assert capture.error is None, '%s unexpectedly failed' % order_case.order_id
            assert result_kind == 'ok', '%s did not deliver a price' % order_case.order_id
            assert order_case.order_id not in run.slips
            assert result_value == _expected_value(order_case)
            continue

        assert capture.error is not None, '%s did not fail' % order_case.order_id
        assert result_kind == 'error'
        _assert_slip(run.slips[order_case.order_id], expected_reasons,
                     context='order')
        _assert_failure_order(order_case.order_id, capture.error, capture.attempts)
        if getattr(result_value, 'skipped', None) is not None:
            _assert_failure_order(order_case.order_id, result_value, capture.attempts)


def _case_a_b():
    return (
        OrderCase('A', old=Quote('OLD-A', {}), mirror=Quote('MIR-A', None)),
        OrderCase('B', old=Quote('OLD-B', {'rate': 0}),
                  mirror=Quote('MIR-B', {'rate': 0.09})),
    )


@pytest.mark.parametrize('echo', [False, True])
def test_rejection_attribution_with_and_without_inspect_echo(echo, capsys):
    case = _case_a_b()
    run = _run_batch(case, echo=echo, debug=False)

    _assert_batch(run, case)

    assert [reason.key for reason in run.slips['A'].reasons] == [
        ('A', 'primary', 'OLD-A', 'rate'),
        ('A', 'mirror', 'MIR-A', 'tax'),
    ]
    assert run.results['B'] == ('ok', 0)
    assert [attempt.candidate for attempt in run.captures['B'].attempts] == ['primary']
    assert all(reason.missing not in ('new', 'record')
               for reason in run.slips['A'].reasons)

    events = run.events
    assert events.index(('error', 'A')) < events.index(('start', 'B'))
    assert events.index(('start', 'B')) < events.index(('reject', 'A'))

    if echo:
        output = capsys.readouterr().out
        assert output.strip(), 'Inspect echo produced no output'
        assert 'records.new' in output
        assert 'OLD-A' in output


@pytest.mark.parametrize('echo', [False, True])
def test_missing_segment_swap_is_attributed_per_quote(echo):
    case = (
        OrderCase('A', old=Quote('OLD-A', {}), mirror=Quote('MIR-A', None)),
        OrderCase('C', old=Quote('OLD-C', None), mirror=Quote('MIR-C', {})),
    )
    run = _run_batch(case, echo=echo, debug=False)

    _assert_batch(run, case)
    assert [reason.key for reason in run.slips['A'].reasons] == [
        ('A', 'primary', 'OLD-A', 'rate'),
        ('A', 'mirror', 'MIR-A', 'tax'),
    ]
    assert [reason.key for reason in run.slips['C'].reasons] == [
        ('C', 'primary', 'OLD-C', 'tax'),
        ('C', 'mirror', 'MIR-C', 'rate'),
    ]


def test_duplicate_quote_ids_stay_scoped_to_each_order():
    case = (
        OrderCase('D1', old=Quote('SHARED', {'rate': 2}),
                  mirror=Quote('SHARED', {'rate': 9})),
        OrderCase('D2', old=Quote('SHARED', {}),
                  mirror=Quote('SHARED', {'rate': 3})),
    )
    run = _run_batch(case, echo=False, debug=False)

    _assert_batch(run, case)
    assert run.results['D1'] == ('ok', 2)
    assert run.results['D2'] == ('ok', 3)
    assert not run.slips
    assert [attempt.candidate for attempt in run.captures['D1'].attempts] == ['primary']
    assert [attempt.candidate for attempt in run.captures['D2'].attempts] == [
        'primary', 'mirror']


def test_duplicate_quote_ids_in_rejections_are_scoped_by_order():
    case = (
        OrderCase('E1', old=Quote('DUP', {}), mirror=Quote('DUP-M', None)),
        OrderCase('E2', old=Quote('DUP', None), mirror=Quote('DUP-M', {})),
    )
    run = _run_batch(case, echo=False, debug=False)

    _assert_batch(run, case)
    assert [reason.key for reason in run.slips['E1'].reasons] == [
        ('E1', 'primary', 'DUP', 'rate'),
        ('E1', 'mirror', 'DUP-M', 'tax'),
    ]
    assert [reason.key for reason in run.slips['E2'].reasons] == [
        ('E2', 'primary', 'DUP', 'tax'),
        ('E2', 'mirror', 'DUP-M', 'rate'),
    ]

    crossed = Slip('E1', tuple(replace(reason, order_id='E2')
                               for reason in run.slips['E1'].reasons))
    with pytest.raises(AssertionError, match='E1|E2'):
        _assert_slip(crossed, _expected_rejection_reasons(case[0]),
                     context='duplicate ids')


def test_primary_and_mirror_success_batches():
    case = (
        OrderCase('P', new=Quote('NEW-P', {'rate': 0}),
                  old=Quote('OLD-P', {'rate': 4}),
                  mirror=Quote('MIR-P', {'rate': 5})),
        OrderCase('M', old=Quote('OLD-M', {}),
                  mirror=Quote('MIR-M', {'rate': 0.5})),
        OrderCase('N', old=Quote('OLD-N', {'rate': 0}),
                  mirror=Quote('MIR-N', {'rate': 7})),
    )
    run = _run_batch(case, echo=False, debug=False)

    _assert_batch(run, case)
    assert run.results['P'] == ('ok', 0)
    assert run.results['M'] == ('ok', 0.5)
    assert run.results['N'] == ('ok', 0)
    assert not run.slips
    assert [attempt.candidate for attempt in run.captures['M'].attempts] == [
        'primary', 'mirror']
    assert all(attempt.candidate != 'mirror'
               for order_id in ('P', 'N')
               for attempt in run.captures[order_id].attempts)


@pytest.mark.parametrize('echo', [False, True])
def test_debug_mode_uses_original_failure_path_and_segment(echo):
    case = _case_a_b()
    run = _run_batch(case, echo=echo, debug=True)

    _assert_batch(run, case)

    capture = run.captures['A']
    outer_error = run.results['A'][1]
    assert outer_error is capture.error
    assert not hasattr(capture.error, '_target_spec_trace')
    assert 'Target-spec trace' not in str(capture.error)

    failed = [attempt for attempt in capture.attempts if attempt.outcome == 'missing']
    skipped = list(capture.error.skipped)
    assert len(failed) == len(skipped)
    for attempt, failure in zip(failed, skipped):
        path_values = failure.path.values()
        assert attempt.missing in path_values
        assert path_values[failure.part_idx] == attempt.missing
        assert failure.part_idx == path_values.index(attempt.missing)
        assert attempt.error is failure

    assert run.results['B'] == ('ok', 0)


def test_crossed_quote_association_is_detected_despite_complete_log():
    case = _case_a_b()
    run = _run_batch(case, echo=False, debug=False)
    capture = run.captures['A']
    primary, mirror = capture.attempts

    crossed_attempts = [
        replace(primary, quote_id=mirror.quote_id),
        replace(mirror, quote_id=primary.quote_id),
    ]
    crossed = _build_slip('A', capture.error, crossed_attempts)

    assert {reason.quote_id for reason in crossed.reasons} == {'OLD-A', 'MIR-A'}
    assert {reason.missing for reason in crossed.reasons} == {'rate', 'tax'}
    assert [reason.detail for reason in crossed.reasons] == [
        reason.detail for reason in run.slips['A'].reasons]

    with pytest.raises(AssertionError, match='A primary'):
        _assert_slip(crossed, _expected_rejection_reasons(case[0]),
                     context='crossed quotes')


@pytest.mark.parametrize('echo', [False, True])
def test_recovered_new_lookup_is_not_a_rejection_reason(echo, capsys):
    case = _case_a_b()
    run = _run_batch(case, echo=echo, debug=False)
    output = capsys.readouterr().out
    if echo:
        assert 'records.new' in output
    else:
        assert not output.strip()

    slip = run.slips['A']
    assert all(reason.missing not in ('new', 'record') for reason in slip.reasons)

    recovered = Reason('A', 'primary', 'NEW-A', 'record',
                       detail="could not access 'new', part 1 of Path('records', 'new')")
    doctored = Slip('A', (recovered,) + slip.reasons)
    assert doctored.reasons[1:] == slip.reasons

    with pytest.raises(AssertionError, match='A primary'):
        _assert_slip(doctored, _expected_rejection_reasons(case[0]),
                     context='recovered new')


def test_exception_failure_order_must_match_the_clean_log():
    case = _case_a_b()
    run = _run_batch(case, echo=False, debug=False)
    capture = run.captures['A']

    class SwappedFailures:
        pass

    swapped = SwappedFailures()
    swapped.skipped = list(reversed(list(capture.error.skipped)))

    with pytest.raises(AssertionError, match='A primary'):
        _build_slip('A', swapped, capture.attempts)
