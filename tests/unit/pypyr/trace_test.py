"""Unit tests for pypyr.trace - the ordered batch validation trace ledger."""
import json

import pytest

from pypyr.errors import Error
from pypyr.trace import (DECISION_PROPAGATE,
                         DECISION_SWALLOW,
                         ERROR,
                         PIPELINE_START,
                         TICKET,
                         RunTrace,
                         close_trace,
                         emit,
                         extract_serial,
                         format_notification,
                         get_active_trace,
                         get_trace,
                         reset_traces,
                         start_trace,
                         trace_session)


class _FormatError(Error):
    pass


class _TransientError(Error):
    pass


class _TicketWriteError(Error):
    pass


@pytest.fixture(autouse=True)
def _reset_trace_registry():
    reset_traces()
    yield
    reset_traces()


# region serial extraction

def test_extract_serial_from_scalar_item():
    """A scalar foreach item is its own serial, including duplicate P7."""
    assert extract_serial('P7') == 'P7'
    assert extract_serial('P7') == extract_serial('P7')
    assert extract_serial(None) is None


def test_extract_serial_from_mapping_item():
    """Mapping items probe the conventional serial key names."""
    assert extract_serial({'serial': 'P7', 'source': 'a.dat'}) == 'P7'
    assert extract_serial({'serialNo': 'SN-1'}) == 'SN-1'
    assert extract_serial({'流水号': 'P7'}) == 'P7'
    assert extract_serial({'seq': 9}) == 9
    assert extract_serial({'source': 'no-serial'}) is None
    assert extract_serial({'serial': '', 'seq': 'S2'}) == 'S2'


# endregion serial extraction

# region session lifecycle

def test_start_trace_sets_active_and_registers():
    trace = start_trace(name='batch')
    assert isinstance(trace, RunTrace)
    assert get_active_trace() is trace
    assert get_trace(trace.trace_id) is trace
    assert get_trace() is trace
    close_trace(trace)
    assert get_active_trace() is None
    # completed trace stays retrievable from the registry
    assert get_trace(trace.trace_id) is trace


def test_trace_session_closes_on_exception():
    with pytest.raises(RuntimeError):
        with trace_session('batch') as trace:
            assert get_active_trace() is trace
            raise RuntimeError('boom')
    assert get_active_trace() is None
    assert get_trace(trace.trace_id) is trace


def test_emit_is_noop_without_active_session():
    assert get_active_trace() is None
    assert emit(ERROR, name='x') is None


def test_nested_sessions_restore_previous_active():
    outer = start_trace('outer')
    inner = start_trace('inner')
    assert get_active_trace() is inner
    close_trace(inner)
    assert get_active_trace() is outer
    close_trace(outer)
    assert get_active_trace() is None


# endregion session lifecycle

# region call correlation

def test_begin_call_links_parent_and_infers_context_mode():
    trace = RunTrace()
    root_context = {'marker': 'root'}
    root_id = trace.begin_call('parent-batch', context=root_context)
    assert trace.calls[0]['parent_call_id'] is None
    assert trace.calls[0]['context_mode'] == 'root'

    # Same context instance -> shared parent context.
    shared_id = trace.begin_call('child-shared', context=root_context)
    assert trace.calls[1]['parent_call_id'] == root_id
    assert trace.calls[1]['context_mode'] == 'parent'
    trace.end_call(shared_id, status='ok')

    # Fresh context -> independent child context, still linked.
    child_context = {}
    independent_id = trace.begin_call('child-independent',
                                     context=child_context)
    assert trace.calls[2]['parent_call_id'] == root_id
    assert trace.calls[2]['context_mode'] == 'independent'

    trace.end_call(independent_id, status='error',
                   error=_FormatError('bad'))
    trace.end_call(root_id, status='ok')

    end_events = [e for e in trace.events if e['kind'] == 'pipeline-end']
    child_end = next(e for e in end_events if e['call_id'] == independent_id)
    assert child_end['status'] == 'error'
    assert child_end['error_name'].endswith('_FormatError')
    assert trace.events[0]['kind'] == PIPELINE_START


# endregion call correlation

# region error correlation and nesting

def test_record_error_marks_source_then_propagation_repeat():
    trace = RunTrace()
    trace.begin_call('parent', context={})
    trace.begin_call('child', context={})

    source = _FormatError('格式错误')
    first = trace.record_error(step='child.validate', exception=source,
                               swallowed=False, line=12)
    assert first['is_source'] is True
    assert first['error_id'] == 'err-1'
    assert first['root_error_id'] == 'err-1'
    assert trace.error_id_for_exception(source) == 'err-1'

    # Same exception object re-recorded at the pype propagation layer.
    propagated = trace.record_error(step='pypyr.steps.pype',
                                    exception=source, swallowed=False)
    assert propagated['error_id'] == 'err-2'
    assert propagated['root_error_id'] == 'err-1'
    assert propagated['propagated_from'] == 'err-1'
    assert propagated['is_source'] is False


def test_failure_scope_nests_handler_error_under_trigger():
    trace = RunTrace()
    source = _FormatError('原退件原因')
    source_event = trace.record_error(step='validate', exception=source,
                                      swallowed=False)
    trigger_id = source_event['error_id']

    trace.record_failure_group(group='write-ticket',
                               trigger_error_id=trigger_id)
    with trace.failure_scope(trigger_id):
        ticket_error = _TicketWriteError('票步骤挂了')
        handler_event = trace.record_error(step='write_ticket',
                                           exception=ticket_error,
                                           swallowed=False)

    assert handler_event['parent_error_id'] == trigger_id
    assert handler_event['is_source'] is False
    # The original source error is untouched and remains the root reason.
    assert source_event['description'] == '原退件原因'
    assert trace.error_id_for_exception(ticket_error) == 'err-2'


# endregion error correlation and nesting

# region occurrence report (synthetic two-file story with duplicate P7)

def test_occurrence_report_distinguishes_three_facts():
    trace = RunTrace(name='nightly-batch')
    trace.begin_call('nightly-batch', context={})

    # Occurrence 1: source format error, custom failure group writes ticket,
    # ticket step succeeds, pype propagates, parent call swallows & continues.
    with trace.occurrence_scope(step='pypyr.steps.call', index=1,
                                item={'serial': 'P7', 'case': 'format'},
                                line=24):
        child_call_1 = trace.begin_call('validate-receipt', context={})
        with trace.group_scope('steps', 'main'):
            format_error = _FormatError('P7 格式错误')
            source = trace.record_error(step='batch.validate_receipt',
                                        exception=format_error,
                                        swallowed=False, line=12)
            trace.record_decision(step='batch.validate_receipt',
                                  action=DECISION_PROPAGATE,
                                  swallowed=False,
                                  exception=format_error)
        trace.record_failure_group(group='write-ticket',
                                   trigger_error_id=source['error_id'])
        with trace.failure_scope(source['error_id']):
            with trace.group_scope('write-ticket', 'failure'):
                trace.record(TICKET, ticket_id='TICKET-P7-foreach-1',
                              serial='P7', path='tickets/ticket-P7-foreach-1.json',
                              group='write-ticket', reason='P7 格式错误')
        trace.end_call(child_call_1, status='error', error=format_error)

        trace.record_error(step='pypyr.steps.pype', exception=format_error,
                           swallowed=False)
        trace.record_decision(step='pypyr.steps.pype',
                              action=DECISION_PROPAGATE, swallowed=False,
                              exception=format_error)
        trace.record_decision(step='pypyr.steps.call',
                              action=DECISION_SWALLOW, swallowed=True,
                              exception=format_error, line=24)

    # Occurrence 2: same serial P7, transient failure retried then success.
    with trace.occurrence_scope(step='pypyr.steps.call', index=2,
                                item={'serial': 'P7', 'case': 'transient'},
                                line=24):
        child_call_2 = trace.begin_call('validate-receipt', context={})
        with trace.group_scope('steps', 'main'):
            transient = _TransientError('临时错误')
            trace.record_retry_attempt(step='batch.validate_receipt',
                                       attempt=1, exception=transient,
                                       will_retry=True)
            trace.record_retry_success(step='batch.validate_receipt',
                                       attempt=2)
        trace.end_call(child_call_2, status='ok')

    trace.end_call(trace.calls[0]['call_id'], status='ok')

    report = trace.batch_report()
    assert report['verdict'] == 'completed-with-rejections'
    assert report['total_occurrences'] == 2
    assert report['valid_delivered'] == 1
    assert report['rejected_count'] == 1

    first, second = report['occurrences']
    assert first['index'] == 1 and first['serial'] == 'P7'
    assert second['index'] == 2 and second['serial'] == 'P7'
    assert first['occurrence_id'] != second['occurrence_id']

    # Sheet 1: exactly one source error, ticket tied to write-ticket group,
    # parent swallow decision locates the call step and foreach position.
    assert first['status'] == 'rejected'
    assert first['source_error_count'] == 1
    assert first['source_error']['name'].endswith('_FormatError')
    assert first['failure_group']['group'] == 'write-ticket'
    assert first['failure_group']['trigger_error_id'] == \
        first['source_error']['error_id']
    assert first['ticket']['written'] is True
    assert first['ticket']['group'] == 'write-ticket'
    assert first['continue_decision']['action'] == DECISION_SWALLOW
    assert first['continue_decision']['step'] == 'pypyr.steps.call'
    assert first['location']['foreach_index'] == 1
    assert first['location']['step'] == 'pypyr.steps.call'
    call_chain = [node['pipeline'] for node in first['propagation_path']]
    assert call_chain == ['nightly-batch', 'validate-receipt']
    child_node = first['propagation_path'][1]
    assert child_node['context_mode'] == 'independent'

    # Sheet 2: one failed attempt + one success, recovered, not rejected.
    assert second['status'] == 'recovered'
    assert second['delivered_valid'] is True
    assert second['source_error'] is None
    assert second['ticket'] is None
    assert second['retry_failed_count'] == 1
    assert second['retry_succeeded'] is True
    assert [a['status'] for a in second['attempts']] == ['failed', 'success']
    assert second['attempts'][0]['will_retry'] is True
    assert second['continue_decision'] is None

    # The raw ledger is chronological and JSON serializable.
    seqs = [event['seq'] for event in trace.events]
    assert seqs == sorted(seqs)
    encoded = json.loads(trace.to_json())
    assert encoded['trace_id'] == trace.trace_id

    notice = format_notification(report)
    assert '#1' in notice and '#2' in notice
    assert notice.count("'P7'") >= 2
    assert 'write-ticket' in notice
    assert 'swallow-continue' in notice
    assert '不算已退件' in notice
    assert '交出有效文件 1 张，退件 1 张' in notice


def test_ticket_write_failure_is_reported_under_source():
    trace = RunTrace(name='ticket-error-batch')
    trace.begin_call('parent', context={})
    with trace.occurrence_scope(step='pypyr.steps.call', index=1,
                                item={'serial': 'P7'}, line=18):
        trace.begin_call('child', context={})
        source = _FormatError('原退件原因')
        source_event = trace.record_error(step='validate',
                                          exception=source, swallowed=False)
        trace.record_failure_group(group='write-ticket',
                                   trigger_error_id=source_event['error_id'])
        with trace.failure_scope(source_event['error_id']):
            handler = _TicketWriteError('票步骤报错')
            trace.record_error(step='write_ticket_fails',
                               exception=handler, swallowed=False)
        trace.record_decision(step='pypyr.steps.call',
                              action=DECISION_SWALLOW, swallowed=True,
                              exception=source)

    report = trace.batch_report()
    occurrence = report['occurrences'][0]
    assert occurrence['status'] == 'rejected'
    assert occurrence['source_error']['name'].endswith('_FormatError')
    assert occurrence['ticket_write_error']['name'].endswith(
        '_TicketWriteError')
    assert occurrence['ticket_write_error']['parent_error_id'] == \
        occurrence['source_error']['error_id']
    notice = format_notification(report)
    assert '挂在引发票的源错误之下' in notice
    assert '原退件原因' in notice


def test_plain_valid_occurrence_is_valid():
    trace = RunTrace()
    trace.begin_call('batch', context={})
    with trace.occurrence_scope(step='echo', index=1, item='P9'):
        trace.record('step-end', step='echo', status='ok')
    report = trace.batch_report()
    assert report['verdict'] == 'all-valid'
    assert report['all_delivered_valid'] is True
    assert report['occurrences'][0]['status'] == 'valid'


def test_audit_compatibility_aliases_share_implementation():
    import pypyr.audit as audit
    from pypyr import trace as trace_module

    assert audit.RunTrace is trace_module.RunTrace
    assert audit.AuditTrail is trace_module.RunTrace
    assert audit.TraceRecorder is trace_module.RunTrace
    assert audit.get_audit_trail is trace_module.get_trace
    assert audit.current_trace is trace_module.get_active_trace

    session = audit.start_trace('alias-batch')
    try:
        assert audit.current_trace() is session
        session.record(audit.FOREACH_ITERATION, foreach_index=1, serial='P7')
        assert len(session) == 1
        assert session[0]['kind'] == 'foreach-iteration'
    finally:
        audit.close_trace(session)


# endregion occurrence report
