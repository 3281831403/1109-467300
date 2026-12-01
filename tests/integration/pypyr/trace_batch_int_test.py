"""End-to-end tests for GSB1109-PERSONAL-41870 nightly batch trace.

These run the actual ``batch/pipelines`` YAML flows through
``pypyr.pipelinerunner`` and assert the operator-visible contract:

- two foreach entries both carrying serial P7 stay distinguishable by their
  1-based foreach occurrence position;
- sheet 1 has exactly one source error, a ticket attributed to the child
  custom ``write-ticket`` failure group, and a traceable parent swallow
  decision at the ``pypyr.steps.call`` layer;
- sheet 2 has one real failed retry attempt followed by a successful attempt
  and is recovered (not rejected);
- a ticket-writing step that itself errors is nested under the triggering
  source error without replacing the original rejection reason;
- child pipelines with an independent context still report into the shared
  trace and records correlate per call via call/parent-call ids;
- the legacy ``runErrors`` context collection is unchanged.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pypyr.pipelinerunner as pipelinerunner  # noqa: E402
from pypyr.trace import (format_notification,
                         get_trace,
                         reset_traces)  # noqa: E402

MAIN_PIPELINE = 'batch/pipelines/nightly-batch'
TICKET_ERROR_PIPELINE = 'batch/pipelines/nightly-batch-ticket-error'
DUPLICATE_P7_PIPELINE = 'tests/pipelines/trace/duplicate-p7'


@pytest.fixture(autouse=True)
def _reset_trace_registry():
    reset_traces()
    yield
    reset_traces()


def _run_batch(pipeline_name, tmp_path):
    out_dir = tmp_path / 'batch-out'
    context = pipelinerunner.run(
        pipeline_name=pipeline_name,
        py_dir=str(ROOT),
        trace=True,
        dict_in={
            'reportDir': str(out_dir),
            'ticketDir': str(out_dir / 'tickets'),
        })
    trace = get_trace()
    assert trace is not None
    return context, trace, out_dir


def _event_seq(trace, **criteria):
    """Return the seq of the first event matching all criteria."""
    for event in trace.events:
        if all(event.get(key) == value for key, value in criteria.items()):
            return event['seq']
    raise AssertionError(f'no event matching {criteria}')


def test_nightly_batch_two_duplicate_p7_occurrences(tmp_path):
    context, trace, out_dir = _run_batch(MAIN_PIPELINE, tmp_path)

    report = context['batchReport']
    assert report['verdict'] == 'completed-with-rejections'
    assert report['total_occurrences'] == 2
    assert report['valid_delivered'] == 1
    assert report['rejected_count'] == 1
    assert report['all_delivered_valid'] is False

    first, second = report['occurrences']
    assert [occurrence['index'] for occurrence in report['occurrences']] == [1, 2]
    assert first['serial'] == 'P7'
    assert second['serial'] == 'P7'
    assert first['occurrence_id'] != second['occurrence_id']

    # Every pipeline invocation is a correlated call; both children used an
    # independent context yet their events are in the parent-visible trace.
    root_call = trace.calls[0]
    assert root_call['pipeline'] == MAIN_PIPELINE
    assert root_call['context_mode'] == 'root'
    assert root_call['status'] == 'ok'

    child_calls = [call for call in trace.calls
                   if call['parent_call_id'] == root_call['call_id']]
    assert len(child_calls) == 2
    assert [call['pipeline'] for call in child_calls] == [
        'validate-receipt', 'validate-receipt']
    assert all(call['context_mode'] == 'independent' for call in child_calls)
    assert child_calls[0]['status'] == 'error'
    assert child_calls[1]['status'] == 'ok'

    # ---- sheet 1: unique source error + ticket + parent continue --------
    assert first['status'] == 'rejected'
    assert first['delivered_valid'] is False
    source = first['source_error']
    assert source is not None
    assert source['name'].endswith('ReceiptFormatError')
    assert first['source_error_count'] == 1

    source_events = [event for event in trace.events
                     if event['kind'] == 'error' and event.get('is_source')]
    assert len(source_events) == 1
    assert source_events[0]['error_id'] == source['error_id']
    assert source_events[0]['step'] == 'batch.intake.validate_receipt'

    propagated = [event for event in trace.events
                  if event['kind'] == 'error'
                  and event.get('propagated_from') == source['error_id']]
    assert any(event['step'] == 'pypyr.steps.pype' for event in propagated)

    failure_group = first['failure_group']
    assert failure_group['group'] == 'write-ticket'
    assert failure_group['trigger_error_id'] == source['error_id']

    ticket = first['ticket']
    assert ticket['written'] is True
    assert ticket['group'] == 'write-ticket'
    ticket_path = Path(ticket['path'])
    assert ticket_path.is_file()
    ticket_payload = json.loads(ticket_path.read_text(encoding='utf-8'))
    assert ticket_payload['serial'] == 'P7'
    assert ticket_payload['foreachIndex'] == 1
    assert ticket_payload['triggerGroup'] == 'write-ticket'
    assert ticket_payload['sourceErrorName'].endswith('ReceiptFormatError')

    decision = first['continue_decision']
    assert decision is not None
    assert decision['action'] == 'swallow-continue'
    assert decision['step'] == 'pypyr.steps.call'
    assert decision['swallowed'] is True
    assert first['location']['step'] == 'pypyr.steps.call'
    assert first['location']['group'] == 'steps'
    assert first['location']['foreach_index'] == 1
    assert isinstance(first['location']['line'], int)

    # Real occurrence order for sheet 1: source error -> failure group ->
    # ticket written -> parent swallow decision.
    seq_source = _event_seq(trace, kind='error',
                            error_id=source['error_id'])
    seq_failure = _event_seq(trace, kind='failure-group',
                              group='write-ticket',
                              trigger_error_id=source['error_id'])
    seq_ticket = _event_seq(trace, kind='ticket',
                           ticket_id=ticket['ticket_id'])
    seq_decision = _event_seq(trace, kind='decision',
                              action='swallow-continue',
                              step='pypyr.steps.call')
    assert seq_source < seq_failure < seq_ticket < seq_decision

    chain = [(node['pipeline'], node['context_mode'])
             for node in first['propagation_path']]
    assert chain == [(MAIN_PIPELINE, 'root'),
                     ('validate-receipt', 'independent')]

    # ---- sheet 2: real retry then success, not a rejection --------------
    assert second['status'] == 'recovered'
    assert second['delivered_valid'] is True
    assert second['source_error'] is None
    assert second['failure_group'] is None
    assert second['ticket'] is None
    assert second['retry_failed_count'] == 1
    assert second['retry_succeeded'] is True

    failed_attempt, success_attempt = second['attempts']
    assert failed_attempt['status'] == 'failed'
    assert failed_attempt['attempt'] == 1
    assert failed_attempt['will_retry'] is True
    assert failed_attempt['error_name'].endswith('RetryableReceiptError')
    assert success_attempt['status'] == 'success'
    assert success_attempt['attempt'] == 2
    assert second['continue_decision'] is None

    retry_events = [event for event in trace.events
                    if event['kind'] == 'retry-attempt']
    assert len(retry_events) == 2
    transient_attempt = next(e for e in retry_events
                             if e['name'].endswith('RetryableReceiptError'))
    assert transient_attempt['will_retry'] is True
    assert any(event['kind'] == 'retry-success' and event['attempt'] == 2
               for event in trace.events)

    # ---- report artifacts and notification -----------------------------
    trace_path = out_dir / 'validation-trace.json'
    notice_path = out_dir / 'notification.txt'
    assert trace_path.is_file()
    assert notice_path.is_file()
    persisted = json.loads(trace_path.read_text(encoding='utf-8'))
    assert persisted['total_occurrences'] == 2
    assert persisted['valid_delivered'] == 1

    notice = notice_path.read_text(encoding='utf-8')
    assert notice == context['batchNotification']
    assert '#1' in notice and '#2' in notice
    assert notice.count('P7') >= 2
    assert 'write-ticket' in notice
    assert 'swallow-continue' in notice
    assert '不算已退件' in notice
    assert '交出有效文件 1 张，退件 1 张' in notice
    assert context['validationTracePath'] == str(trace_path)
    assert context['notificationPath'] == str(notice_path)

    # ---- legacy runErrors still works for old scripts -------------------
    assert len(context['runErrors']) == 1
    legacy_error = context['runErrors'][0]
    assert legacy_error['name'].endswith('ReceiptFormatError')
    assert legacy_error['step'] == 'pypyr.steps.pype'
    assert legacy_error['swallowed'] is False


def test_ticket_writer_error_is_nested_under_source_error(tmp_path):
    context, trace, out_dir = _run_batch(TICKET_ERROR_PIPELINE, tmp_path)

    report = context['batchReport']
    occurrence = report['occurrences'][0]
    assert occurrence['index'] == 1
    assert occurrence['serial'] == 'P7'
    assert occurrence['status'] == 'rejected'

    source = occurrence['source_error']
    handler_error = occurrence['ticket_write_error']
    assert source is not None
    assert handler_error is not None
    assert source['name'].endswith('ReceiptFormatError')
    assert handler_error['name'].endswith('SupplementTicketWriteError')

    # The ticket step error is recorded under the error that triggered the
    # ticket group, and the failure group was triggered by the source error.
    assert handler_error['parent_error_id'] == source['error_id']
    assert occurrence['failure_group']['trigger_error_id'] == \
        source['error_id']

    handler_events = [event for event in trace.events
                      if event['kind'] == 'error'
                      and event.get('parent_error_id') == source['error_id']]
    assert len(handler_events) == 1
    assert handler_events[0]['name'].endswith('SupplementTicketWriteError')
    assert handler_events[0]['step'] == 'batch.intake.write_ticket_fails'

    # The original rejection reason is never replaced: the propagated error
    # chain is still the format error.
    propagated = [event for event in trace.events
                  if event['kind'] == 'error'
                  and event.get('propagated_from') == source['error_id']]
    assert propagated
    assert all(event['name'].endswith('ReceiptFormatError')
               for event in propagated)

    # The failing writer produced no ticket artifact.
    tickets_dir = out_dir / 'tickets'
    assert not tickets_dir.exists() or not any(tickets_dir.iterdir())

    notice = (out_dir / 'notification.txt').read_text(encoding='utf-8')
    assert '挂在引发票的源错误之下' in notice
    assert 'ReceiptFormatError' in notice
    assert 'SupplementTicketWriteError' in notice


def test_trace_can_be_activated_by_yaml_trace_key(tmp_path):
    """A top-level ``trace: true`` yaml key activates tracing without API."""
    reset_traces()
    out_dir = tmp_path / 'yaml-activated-out'
    context = pipelinerunner.run(
        pipeline_name=MAIN_PIPELINE,
        py_dir=str(ROOT),
        dict_in={
            'reportDir': str(out_dir),
            'ticketDir': str(out_dir / 'tickets'),
        })

    assert hasattr(context['runTrace'], 'batch_report')
    assert context['batchReport']['total_occurrences'] == 2
    assert (out_dir / 'validation-trace.json').is_file()
    assert (out_dir / 'notification.txt').is_file()
    trace = get_trace()
    assert trace is not None
    assert any(event['kind'] == 'foreach-iteration'
               for event in trace.events)


def test_scalar_duplicate_p7_entries_resolve_to_foreach_positions():
    """Two scalar foreach items both literally 'P7' stay distinct by index."""
    reset_traces()
    context = pipelinerunner.run(
        pipeline_name=DUPLICATE_P7_PIPELINE,
        trace=True)

    assert hasattr(context['runTrace'], 'batch_report')
    trace = get_trace()
    report = trace.batch_report()

    assert report['total_occurrences'] == 2
    occurrences = report['occurrences']
    assert [occurrence['index'] for occurrence in occurrences] == [1, 2]
    assert [occurrence['serial'] for occurrence in occurrences] == ['P7', 'P7']
    assert occurrences[0]['occurrence_id'] != occurrences[1]['occurrence_id']
    assert occurrences[0]['location']['foreach_index'] == 1
    assert occurrences[1]['location']['foreach_index'] == 2
    assert occurrences[0]['location']['step'] == 'pypyr.steps.echo'
    assert all(occurrence['status'] == 'valid' for occurrence in occurrences)

    notice = format_notification(report)
    assert 'foreach 实际位置 #1' in notice
    assert 'foreach 实际位置 #2' in notice
    assert notice.count("'P7'") == 2
