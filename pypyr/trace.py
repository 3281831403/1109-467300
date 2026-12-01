"""Ordered execution trace (校验经过) for a pypyr batch.

The trace is an opt-in, side-channel event ledger. It records what actually
happened while a batch ran - every pipeline call, every foreach occurrence,
every step attempt (including retries), every failure-group trigger, every
error nesting and every continue/swallow/propagate decision - in real
occurrence order.

Why a side-channel rather than just another context collection:

- ``runErrors`` stays exactly as it is for existing scripts. It is a flat
  list of error dictionaries attached to whichever context ran the failing
  step. A child pipeline invoked with ``useParentContext: False`` gets its
  own fresh context, so its ``runErrors`` are invisible to the parent.
- A :class:`RunTrace` lives in a context-local active session that follows
  the synchronous call chain regardless of which ``Context`` instance a
  child pipeline uses. Every record carries the ``call_id`` of the pipeline
  invocation that produced it and a ``parent_call_id`` link, so records can
  be correlated per call even across independent contexts.
- Duplicate business serial numbers (流水号) do not identify an occurrence.
  Each foreach iteration gets a unique ``occurrence_id`` plus a 1-based
  ``foreach_index`` and the source item/location, so a notification can
  point at the actual foreach position even when both items carry ``P7``.

Tracing is inert unless a session is active. Activate it with
:func:`start_trace`, :func:`trace_session`, the ``trace=True`` argument to
:func:`pypyr.pipelinerunner.run`, the top-level ``trace: true`` pipeline
key, or the ``PYPYR_TRACE`` environment variable.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import time
import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any

from pypyr.errors import (ControlOfFlowInstruction,
                          Stop,
                          get_error_name)

logger = logging.getLogger(__name__)

# region event kinds

PIPELINE_START = 'pipeline-start'
PIPELINE_END = 'pipeline-end'
PYPE_CALL = 'pype-call'
GROUP_START = 'group-start'
GROUP_END = 'group-end'
STEP_START = 'step-start'
STEP_END = 'step-end'
FOREACH_ITERATION = 'foreach-iteration'
ERROR = 'error'
RETRY_ATTEMPT = 'retry-attempt'
RETRY_SUCCESS = 'retry-success'
FAILURE_GROUP = 'failure-group'
TICKET = 'ticket'
DECISION = 'decision'

# endregion event kinds

# region decision actions

DECISION_PROPAGATE = 'propagate'
DECISION_SWALLOW = 'swallow-continue'
DECISION_RETRY = 'retry'

# endregion decision actions

# region occurrence status

STATUS_VALID = 'valid'
STATUS_RECOVERED = 'recovered'
STATUS_REJECTED = 'rejected'
STATUS_FAILED = 'failed'

# endregion occurrence status

_SERIAL_KEYS = (
    'serial', 'serialNo', 'serial_no', 'serialNumber', 'serial_number',
    '流水号', 'seq', 'sequence', 'sequenceNo', 'docNo', 'documentNo',
    'receiptNo', 'receipt_no', 'number', 'no',
)

_ACTIVE_TRACE: contextvars.ContextVar[RunTrace | None] = (
    contextvars.ContextVar('pypyr_active_trace', default=None))

# Completed sessions retained for API consumers that did not keep the
# RunTrace reference. Tests reset this with reset_traces().
_REGISTRY: list[RunTrace] = []
_REGISTRY_LIMIT = 64


def env_enabled() -> bool:
    """Return True if tracing is switched on via the PYPYR_TRACE env var."""
    return os.environ.get('PYPYR_TRACE', '').strip().lower() in (
        '1', 'true', 'yes', 'on')


def extract_serial(item: Any) -> Any:
    """Best-effort extraction of a business serial (流水号) from a foreach item.

    Scalar items (e.g. the literal ``P7``) are themselves the serial. Mapping
    items are probed for the conventional serial key names.

    Args:
        item: The current ``i`` value of a foreach loop.

    Returns:
        The serial value, or None if the item carries no recognisable serial.
    """
    if isinstance(item, Mapping):
        for key in _SERIAL_KEYS:
            value = item.get(key)
            if value is not None and value != '':
                return value
        return None
    return item if item is not None else None


def start_trace(name: str | None = None) -> RunTrace:
    """Start a new trace session and make it the active trace.

    The active trace is picked up by the pypyr runner instrumentation for
    the remainder of the current synchronous call chain, including child
    pipelines that run with an independent context.

    Args:
        name: Optional human-readable name (usually the root pipeline name).

    Returns:
        The new active RunTrace.
    """
    trace = RunTrace(name=name)
    trace._token = _ACTIVE_TRACE.set(trace)  # type: ignore[attr-defined]
    _REGISTRY.append(trace)
    if len(_REGISTRY) > _REGISTRY_LIMIT:
        del _REGISTRY[:-_REGISTRY_LIMIT]
    logger.debug('trace session started: %s', trace.trace_id)
    return trace


def close_trace(trace: RunTrace | None = None) -> None:
    """Close a trace session and restore the previously active trace.

    The trace object remains available through :func:`get_trace` and the
    registry. This never raises.

    Args:
        trace: The trace to close. If None, closes the currently active trace.
    """
    active = trace or _ACTIVE_TRACE.get()
    if active is None:
        return
    token = getattr(active, '_token', None)
    if token is not None:
        try:
            _ACTIVE_TRACE.reset(token)
        except (LookupError, ValueError):
            _ACTIVE_TRACE.set(None)
        active._token = None  # type: ignore[attr-defined]
    logger.debug('trace session closed: %s', active.trace_id)


@contextmanager
def trace_session(name: str | None = None):
    """Context manager wrapping a run with a trace session.

    Yields the :class:`RunTrace`. The session is always closed on exit.
    """
    trace = start_trace(name=name)
    try:
        yield trace
    finally:
        close_trace(trace)


def get_active_trace() -> RunTrace | None:
    """Return the trace for the current call chain, or None if tracing off."""
    return _ACTIVE_TRACE.get()


def get_trace(trace_id: str | None = None) -> RunTrace | None:
    """Return a retained trace by id, or the most recent trace.

    Args:
        trace_id: Optional trace id. When omitted returns the latest retained
            trace (which may still be active).
    """
    if trace_id is not None:
        for trace in reversed(_REGISTRY):
            if trace.trace_id == trace_id:
                return trace
        active = _ACTIVE_TRACE.get()
        if active is not None and active.trace_id == trace_id:
            return active
        return None
    active = _ACTIVE_TRACE.get()
    if active is not None:
        return active
    return _REGISTRY[-1] if _REGISTRY else None


def reset_traces() -> None:
    """Clear the trace registry and active session. Primarily for tests."""
    _REGISTRY.clear()
    _ACTIVE_TRACE.set(None)


def emit(kind: str, **fields: Any) -> dict[str, Any] | None:
    """Append an event to the active trace. No-op when tracing is inactive.

    Instrumentation call sites use this (or the :class:`RunTrace` helper
    methods). Exceptions in tracing must never affect pipeline execution, so
    all errors are logged at debug level and swallowed.

    Args:
        kind: One of the ``EVENT_*`` constants.
        **fields: Event payload.

    Returns:
        The recorded event dictionary, or None when no trace is active.
    """
    trace = _ACTIVE_TRACE.get()
    if trace is None:
        return None
    try:
        return trace.record(kind, **fields)
    except Exception:  # pragma: no cover - defensive side-channel guard
        logger.debug('trace emit failed for kind %s', kind, exc_info=True)
        return None


def record_ticket(*, ticket_id: str | None = None,
                  serial: Any = None,
                  path: str | None = None,
                  group: str | None = None,
                  reason: str | None = None,
                  **extra: Any) -> dict[str, Any] | None:
    """Record a supplement-ticket (补件票) being written.

    This is a convenience for custom ticket-writing steps. The event is
    correlated automatically with the current foreach occurrence, pipeline
    call and - when the ticket step runs inside a failure group - the error
    that triggered the group.

    Args:
        ticket_id: Ticket identifier. Generated when omitted.
        serial: Business serial (流水号). Defaults to the occurrence serial.
        path: Destination path of the ticket artifact, if any.
        group: Name of the handling group that triggered the ticket.
        reason: Original rejection reason the ticket is for.
        **extra: Additional ticket fields.
    """
    trace = get_active_trace()
    if trace is None:
        return None
    occurrence = trace.current_occurrence
    payload: dict[str, Any] = dict(extra)
    payload.update({
        'ticket_id': ticket_id or f'TICKET-{uuid.uuid4().hex[:12]}',
        'serial': serial if serial is not None else (
            occurrence.get('serial') if occurrence else None),
        'path': path,
        'group': group,
        'reason': reason,
    })
    return trace.record(TICKET, **payload)


class RunTrace:
    """The ordered ledger of one traced batch/run.

    Attributes:
        trace_id: Unique id for this trace session.
        name: Optional root pipeline / batch name.
        started_at: Unix timestamp when the trace started.
        events: Ordered list of event records (the 校验经过 ledger).
        calls: Ordered list of pipeline-call records keyed by ``call_id``.
    """

    def __init__(self, name: str | None = None) -> None:
        """Initialize an empty trace ledger."""
        self.trace_id = f'trace-{uuid.uuid4().hex[:12]}'
        self.name = name
        self.started_at = time.time()
        self.events: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []

        self._event_seq = 0
        self._call_seq = 0
        self._occurrence_seq = 0
        self._error_seq = 0

        self._call_stack: list[dict[str, Any]] = []
        self._group_stack: list[dict[str, Any]] = []
        self._occurrence_stack: list[dict[str, Any]] = []
        self._failure_trigger_stack: list[str] = []

        # Exception object identity -> first error event id. Strong refs keep
        # ids stable for the lifetime of the trace.
        self._exception_ids: dict[int, str] = {}
        self._exception_refs: list[BaseException] = []

        self._token: contextvars.Token | None = None

    # The ledger doubles as the ordered list of records: ``trace[0]`` /
    # ``for record in trace`` / ``len(trace)`` all address the event records,
    # mirroring how scripts consume ``runErrors``.
    @property
    def records(self) -> list[dict[str, Any]]:
        """Ordered event records (alias for :attr:`events`)."""
        return self.events

    def __len__(self) -> int:
        return len(self.events)

    def __getitem__(self, index):
        return self.events[index]

    def __iter__(self):
        return iter(self.events)

    def __bool__(self) -> bool:
        return bool(self.events)

    # region recording primitives

    def record(self, kind: str, **fields: Any) -> dict[str, Any]:
        """Append a fully-correlated event to the ledger.

        Correlation fields (seq, timestamp, call id, pipeline, group,
        foreach occurrence) are filled from the active stacks unless the
        caller supplied them explicitly.

        Args:
            kind: Event kind constant.
            **fields: Event-specific fields.

        Returns:
            The stored event dictionary.
        """
        self._event_seq += 1
        event: dict[str, Any] = {
            'seq': self._event_seq,
            'ts': round(time.time(), 6),
            'kind': kind,
            'trace_id': self.trace_id,
        }

        current_call = self._call_stack[-1] if self._call_stack else None
        if current_call is not None:
            event.setdefault('call_id', current_call['call_id'])
            event.setdefault('pipeline', current_call['pipeline'])
            event.setdefault('depth', current_call['depth'])

        current_group = self._group_stack[-1] if self._group_stack else None
        if current_group is not None:
            event.setdefault('group', current_group['name'])
            event.setdefault('group_role', current_group['role'])

        current_occurrence = (
            self._occurrence_stack[-1] if self._occurrence_stack else None)
        if current_occurrence is not None:
            event.setdefault('occurrence_id', current_occurrence['id'])
            event.setdefault('foreach_index', current_occurrence['index'])

        event.update(fields)
        self.events.append(event)
        return event

    def begin_call(self, pipeline: str, *,
                   context: Any = None,
                   parent_call_id: str | None = None,
                   context_mode: str | None = None) -> str:
        """Open a pipeline invocation record.

        The context mode is inferred from context identity against the parent
        call: a child running on the same Context shares the parent context
        ('parent'); a child handed a fresh Context (pype with
        useParentContext: False / args) is 'independent'. The trace itself is
        shared either way, so parent batches still see child events.

        Args:
            pipeline: Pipeline name (sans .yaml).
            context: The Context instance the pipeline runs with.
            parent_call_id: Explicit parent call id. Defaults to the current
                top of the call stack.
            context_mode: Optional explicit mode override.

        Returns:
            The new call id.
        """
        self._call_seq += 1
        call_id = f'call-{self._call_seq}'
        parent_record = self._call_stack[-1] if self._call_stack else None
        parent = parent_call_id or (
            parent_record['call_id'] if parent_record else None)
        depth = len(self._call_stack) + 1

        if context_mode is None:
            if parent_record is None:
                context_mode = 'root'
            elif context is not None and \
                    parent_record.get('context_id') == id(context):
                context_mode = 'parent'
            else:
                context_mode = 'independent'

        call_record = {
            'call_id': call_id,
            'parent_call_id': parent,
            'pipeline': pipeline,
            'depth': depth,
            'context_mode': context_mode,
            'context_id': id(context) if context is not None else None,
            'status': 'running',
            'started_seq': self._event_seq + 1,
        }
        self.calls.append(call_record)
        self._call_stack.append(call_record)
        self.record(PIPELINE_START,
                    call_id=call_id,
                    parent_call_id=parent,
                    pipeline=pipeline,
                    depth=depth,
                    context_mode=context_mode,
                    context_id=call_record['context_id'])
        return call_id

    def end_call(self, call_id: str, *,
                 status: str = 'ok',
                 error: BaseException | None = None) -> None:
        """Close a pipeline invocation record with its outcome."""
        call_record = None
        if self._call_stack and self._call_stack[-1]['call_id'] == call_id:
            call_record = self._call_stack.pop()
        else:
            for record in reversed(self._call_stack):
                if record['call_id'] == call_id:
                    call_record = record
                    self._call_stack.remove(record)
                    break

        fields: dict[str, Any] = {'call_id': call_id, 'status': status}
        if error is not None:
            fields['error_name'] = get_error_name(error)
            fields['error_message'] = str(error)
            error_id = self.error_id_for_exception(error)
            if error_id:
                fields['error_id'] = error_id
        self.record(PIPELINE_END, **fields)
        if call_record is not None:
            call_record['status'] = status
            call_record['ended_seq'] = self._event_seq

    @contextmanager
    def group_scope(self, name: str, role: str = 'main'):
        """Scope a step-group execution, emitting group start/end events."""
        group_record = {'name': name, 'role': role}
        self._group_stack.append(group_record)
        self.record(GROUP_START, group=name, group_role=role)
        try:
            yield group_record
        except (ControlOfFlowInstruction, Stop) as control:
            # Jump/Call/Stop are flow instructions, not failures.
            self.record(GROUP_END, group=name, group_role=role,
                        status='control',
                        control=get_error_name(control))
            raise
        except Exception as exc:
            self.record(GROUP_END, group=name, group_role=role,
                        status='error',
                        error_name=get_error_name(exc),
                        error_message=str(exc))
            raise
        else:
            self.record(GROUP_END, group=name, group_role=role,
                        status='ok')
        finally:
            if self._group_stack and self._group_stack[-1] is group_record:
                self._group_stack.pop()

    @contextmanager
    def occurrence_scope(self, *, step: str, index: int, item: Any,
                         line: int | None = None,
                         col: int | None = None,
                         group: str | None = None):
        """Scope one foreach iteration and emit the occurrence anchor.

        The anchor is the stable back-reference for a notification: it has
        the 1-based ``index`` (the actual foreach position), the raw item and
        the extracted serial, so duplicate serials stay distinguishable. The
        group is taken from the active group scope when not given explicitly.
        """
        self._occurrence_seq += 1
        occurrence_id = f'occ-{self._occurrence_seq}'
        serial = extract_serial(item)
        active_group = group or (
            self._group_stack[-1]['name'] if self._group_stack else None)
        occurrence = {
            'id': occurrence_id,
            'step': step,
            'index': index,
            'item': item,
            'serial': serial,
            'line': line,
            'col': col,
            'group': active_group,
        }
        self._occurrence_stack.append(occurrence)
        self.record(FOREACH_ITERATION,
                    occurrence_id=occurrence_id,
                    foreach_index=index,
                    step=step,
                    line=line,
                    col=col,
                    group=active_group,
                    group_role=(self._group_stack[-1]['role']
                                if self._group_stack else None),
                    item=item,
                    serial=serial,
                    location=self._location(step=step, group=active_group,
                                           line=line, index=index))
        try:
            yield occurrence
        finally:
            if self._occurrence_stack and \
                    self._occurrence_stack[-1]['id'] == occurrence_id:
                self._occurrence_stack.pop()

    @contextmanager
    def failure_scope(self, trigger_error_id: str | None):
        """Mark errors emitted inside a failure group as children of trigger.

        The ticket-writing step failing inside the custom failure group is
        recorded with ``parent_error_id`` pointing at the original rejection
        error instead of replacing it.
        """
        if trigger_error_id:
            self._failure_trigger_stack.append(trigger_error_id)
        try:
            yield
        finally:
            if trigger_error_id and self._failure_trigger_stack and \
                    self._failure_trigger_stack[-1] == trigger_error_id:
                self._failure_trigger_stack.pop()

    def record_failure_group(self, *, group: str,
                              trigger_error: BaseException | None = None,
                              trigger_error_id: str | None = None) -> dict:
        """Record that a failure/handling group ran for a triggering error."""
        if trigger_error_id is None and trigger_error is not None:
            trigger_error_id = self.error_id_for_exception(trigger_error)
        return self.record(FAILURE_GROUP,
                           group=group,
                           trigger_error_id=trigger_error_id,
                           trigger_error_name=(
                               get_error_name(trigger_error)
                               if trigger_error is not None else None),
                           trigger_error_message=(
                               str(trigger_error)
                               if trigger_error is not None else None))

    def record_error(self, *, step: str, exception: BaseException,
                     swallowed: bool,
                     line: int | None = None,
                     col: int | None = None,
                     on_error: Any = None) -> dict[str, Any]:
        """Record a step error, correlating repeats of the same exception.

        Every error ledger event gets its own ``error_id``. The first time an
        exception object is seen it is the source error and its id is stored
        as the exception's root id; the same object re-recorded while
        propagating across pype/call layers carries ``root_error_id`` and
        ``propagated_from`` pointing at that source event. Errors raised
        inside a failure group get ``parent_error_id`` set to the error that
        triggered the group.
        """
        self._error_seq += 1
        error_id = f'err-{self._error_seq}'

        root_error_id = self._exception_ids.get(id(exception))
        is_repeat = root_error_id is not None
        if not is_repeat:
            root_error_id = error_id
            self._exception_ids[id(exception)] = error_id
            self._exception_refs.append(exception)

        parent_error_id = (
            self._failure_trigger_stack[-1]
            if self._failure_trigger_stack else None)

        event = self.record(
            ERROR,
            error_id=error_id,
            root_error_id=root_error_id,
            step=step,
            line=line,
            col=col,
            name=get_error_name(exception),
            description=str(exception),
            swallowed=bool(swallowed),
            custom_error=on_error or {},
            parent_error_id=parent_error_id,
            propagated_from=(root_error_id if is_repeat else None),
            is_source=(not is_repeat and parent_error_id is None),
        )
        return event

    def error_id_for_exception(self, exception: BaseException) -> str | None:
        """Return the error event id previously recorded for an exception."""
        return self._exception_ids.get(id(exception))

    def record_decision(self, *, step: str, action: str,
                        swallowed: bool,
                        exception: BaseException | None = None,
                        level: str = 'step',
                        detail: str | None = None,
                        line: int | None = None,
                        col: int | None = None) -> dict[str, Any]:
        """Record a continue/propagate/retry decision made at some level."""
        error_id = None
        error_name = None
        if exception is not None:
            error_id = self.error_id_for_exception(exception)
            error_name = get_error_name(exception)
        return self.record(DECISION,
                           step=step,
                           level=level,
                           action=action,
                           swallowed=bool(swallowed),
                           error_id=error_id,
                           error_name=error_name,
                           detail=detail,
                           line=line,
                           col=col)

    def record_retry_attempt(self, *, step: str, attempt: int,
                             exception: BaseException,
                             will_retry: bool) -> dict[str, Any]:
        """Record one failed retry iteration and whether another follows."""
        return self.record(RETRY_ATTEMPT,
                           step=step,
                           attempt=attempt,
                           status='failed',
                           will_retry=bool(will_retry),
                           error_id=self.error_id_for_exception(exception),
                           name=get_error_name(exception),
                           description=str(exception))

    def record_retry_success(self, *, step: str, attempt: int) -> dict[str, Any]:
        """Record the successful attempt after one or more failed attempts."""
        return self.record(RETRY_SUCCESS,
                           step=step,
                           attempt=attempt,
                           status='ok')

    @property
    def current_occurrence(self) -> dict[str, Any] | None:
        """The foreach occurrence currently executing, if any."""
        return self._occurrence_stack[-1] if self._occurrence_stack else None

    # endregion recording primitives

    # region reporting

    @staticmethod
    def _location(*, step: str | None, group: str | None,
                  line: int | None, index: int | None) -> dict[str, Any]:
        """Build the human/notification back-reference to a yaml position."""
        return {
            'group': group,
            'step': step,
            'line': line,
            'col': None,
            'foreach_index': index,
        }

    def events_of_call(self, call_id: str) -> list[dict[str, Any]]:
        """Return events belonging to one pipeline call in order."""
        return [event for event in self.events
                if event.get('call_id') == call_id]

    def occurrence_summaries(self) -> list[dict[str, Any]]:
        """Aggregate the ledger into one summary per foreach occurrence.

        This is the per-source-file view the warehouse notification needs:
        source error (once), ticket + triggering group, the continue decision
        at the level that made it, real retry attempts vs success, and the
        final delivered status.
        """
        anchors = [event for event in self.events
                   if event['kind'] == FOREACH_ITERATION]
        summaries: list[dict[str, Any]] = []
        for anchor in anchors:
            occurrence_id = anchor['occurrence_id']
            occ_events = [event for event in self.events
                          if event.get('occurrence_id') == occurrence_id]
            summaries.append(self._summarize_occurrence(anchor, occ_events))
        return summaries

    def _summarize_occurrence(self, anchor: dict[str, Any],
                              events: list[dict[str, Any]]) -> dict[str, Any]:
        """Build the summary for a single foreach anchor."""
        error_events = [e for e in events if e['kind'] == ERROR]
        source_errors = [e for e in error_events if e.get('is_source')]
        # Fallback for events recorded before is_source existed / synthetic:
        # an error with no parent and no propagation link is a source.
        if not source_errors:
            source_errors = [
                e for e in error_events
                if not e.get('parent_error_id')
                and not e.get('propagated_from')]

        ticket_events = [e for e in events if e['kind'] == TICKET]
        failure_events = [e for e in events if e['kind'] == FAILURE_GROUP]
        decision_events = [e for e in events if e['kind'] == DECISION]
        retry_attempts = [e for e in events if e['kind'] == RETRY_ATTEMPT]
        retry_successes = [e for e in events if e['kind'] == RETRY_SUCCESS]

        handler_errors = [
            e for e in error_events if e.get('parent_error_id')]

        attempts: list[dict[str, Any]] = []
        for attempt_event in retry_attempts:
            attempts.append({
                'attempt': attempt_event.get('attempt'),
                'status': 'failed',
                'will_retry': attempt_event.get('will_retry'),
                'error_name': attempt_event.get('name'),
                'error_message': attempt_event.get('description'),
                'step': attempt_event.get('step'),
            })
        for success_event in retry_successes:
            attempts.append({
                'attempt': success_event.get('attempt'),
                'status': 'success',
                'will_retry': None,
                'error_name': None,
                'error_message': None,
                'step': success_event.get('step'),
            })
        attempts.sort(key=lambda item: (item['attempt'] is None,
                                        item['attempt'] or 0))

        primary_source = source_errors[0] if source_errors else None
        primary_trigger = None
        if primary_source is not None:
            for failure_event in failure_events:
                if failure_event.get('trigger_error_id') == \
                        primary_source['error_id']:
                    primary_trigger = failure_event
                    break
            if primary_trigger is None and failure_events:
                primary_trigger = failure_events[0]

        ticket = None
        if ticket_events:
            ticket_event = ticket_events[-1]
            ticket = {
                'written': True,
                'ticket_id': ticket_event.get('ticket_id'),
                'serial': ticket_event.get('serial'),
                'path': ticket_event.get('path'),
                'group': ticket_event.get('group') or (
                    primary_trigger.get('group')
                    if primary_trigger else None),
                'reason': ticket_event.get('reason'),
            }
        elif primary_trigger is not None:
            ticket = {
                'written': False,
                'ticket_id': None,
                'serial': anchor.get('serial'),
                'path': None,
                'group': primary_trigger.get('group'),
                'reason': (primary_source or {}).get('description'),
            }

        continue_decisions = [
            {
                'level': decision.get('level'),
                'step': decision.get('step'),
                'action': decision.get('action'),
                'swallowed': decision.get('swallowed'),
                'error_id': decision.get('error_id'),
                'detail': decision.get('detail'),
                'seq': decision.get('seq'),
            }
            for decision in decision_events
            if decision.get('action') in (
                DECISION_SWALLOW, DECISION_PROPAGATE)
        ]

        swallow_decisions = [
            decision for decision in continue_decisions
            if decision['action'] == DECISION_SWALLOW]

        ticket_failure = handler_errors[0] if handler_errors else None

        recovered = bool(retry_successes) and not source_errors
        if recovered:
            status = STATUS_RECOVERED
        elif source_errors:
            # A source error counts as a rejection when a handling group/ticket
            # ran or an explicit continue (swallow) decision kept the batch
            # going; otherwise it propagated and aborted the occurrence.
            handled_as_rejection = (
                bool(ticket_events)
                or primary_trigger is not None
                or bool(swallow_decisions))
            status = STATUS_REJECTED if handled_as_rejection else STATUS_FAILED
        else:
            status = STATUS_VALID

        propagation_path = self._propagation_path(events)

        return {
            'occurrence_id': anchor['occurrence_id'],
            'index': anchor.get('foreach_index'),
            'serial': anchor.get('serial'),
            'item': anchor.get('item'),
            'location': anchor.get('location') or {
                'pipeline': anchor.get('pipeline'),
                'group': anchor.get('group'),
                'step': anchor.get('step'),
                'line': anchor.get('line'),
                'col': anchor.get('col'),
                'foreach_index': anchor.get('foreach_index'),
            },
            'status': status,
            'delivered_valid': status in (STATUS_VALID, STATUS_RECOVERED),
            'source_error': self._error_brief(primary_source)
            if primary_source else None,
            'source_error_count': len({
                e.get('error_id') for e in source_errors}),
            'propagated_errors': [
                self._error_brief(e) for e in error_events
                if e.get('propagated_from')
            ],
            'failure_group': (
                self._failure_brief(primary_trigger)
                if primary_trigger else None),
            'ticket': ticket,
            'ticket_write_error': self._error_brief(ticket_failure)
            if ticket_failure else None,
            'handler_errors': [self._error_brief(e)
                               for e in handler_errors],
            'attempts': attempts,
            'retry_failed_count': len(retry_attempts),
            'retry_succeeded': bool(retry_successes),
            'decisions': continue_decisions,
            'continue_decision': (
                swallow_decisions[-1] if swallow_decisions else None),
            'propagation_path': propagation_path,
            'event_seqs': [e['seq'] for e in events],
        }

    @staticmethod
    def _error_brief(event: dict[str, Any] | None) -> dict[str, Any] | None:
        if event is None:
            return None
        return {
            'error_id': event.get('error_id'),
            'name': event.get('name'),
            'description': event.get('description'),
            'step': event.get('step'),
            'line': event.get('line'),
            'col': event.get('col'),
            'pipeline': event.get('pipeline'),
            'call_id': event.get('call_id'),
            'swallowed': event.get('swallowed'),
            'parent_error_id': event.get('parent_error_id'),
            'propagated_from': event.get('propagated_from'),
        }

    @staticmethod
    def _failure_brief(event: dict[str, Any]) -> dict[str, Any]:
        return {
            'group': event.get('group'),
            'trigger_error_id': event.get('trigger_error_id'),
            'trigger_error_name': event.get('trigger_error_name'),
            'trigger_error_message': event.get('trigger_error_message'),
            'seq': event.get('seq'),
        }

    def _propagation_path(self, occurrence_events: list[dict[str, Any]]
                          ) -> list[dict[str, Any]]:
        """Return the ordered pipeline-call chain touched by an occurrence."""
        call_ids: list[str] = []
        for event in occurrence_events:
            call_id = event.get('call_id')
            if call_id and call_id not in call_ids:
                call_ids.append(call_id)
        calls_by_id = {call['call_id']: call for call in self.calls}
        path: list[dict[str, Any]] = []
        for call_id in call_ids:
            call = calls_by_id.get(call_id)
            if call:
                path.append({
                    'call_id': call['call_id'],
                    'parent_call_id': call.get('parent_call_id'),
                    'pipeline': call.get('pipeline'),
                    'context_mode': call.get('context_mode'),
                    'status': call.get('status'),
                })
            else:
                path.append({'call_id': call_id})
        return path

    def batch_report(self) -> dict[str, Any]:
        """Build the full batch 校验经过 report (JSON-serializable)."""
        occurrences = self.occurrence_summaries()
        valid_delivered = sum(
            1 for occurrence in occurrences
            if occurrence['delivered_valid'])
        rejected = sum(
            1 for occurrence in occurrences
            if occurrence['status'] == STATUS_REJECTED)
        failed = sum(
            1 for occurrence in occurrences
            if occurrence['status'] == STATUS_FAILED)

        root_call = self.calls[0] if self.calls else None
        root_status = root_call['status'] if root_call else 'unknown'
        if not occurrences:
            verdict = ('completed' if root_status in ('ok', 'running')
                       else 'aborted')
        elif failed or (root_status == 'error' and rejected == 0):
            verdict = 'aborted'
        elif rejected:
            verdict = 'completed-with-rejections'
        else:
            verdict = 'all-valid'

        return {
            'trace_id': self.trace_id,
            'batch': self.name,
            'started_at': self.started_at,
            'generated_at': time.time(),
            'root_pipeline': root_call['pipeline'] if root_call else self.name,
            'root_status': root_status,
            'verdict': verdict,
            'total_occurrences': len(occurrences),
            'valid_delivered': valid_delivered,
            'rejected_count': rejected,
            'failed_count': failed,
            'all_delivered_valid': (
                bool(occurrences) and valid_delivered == len(occurrences)),
            'occurrences': occurrences,
            'calls': self.calls,
            'events': self.events,
        }

    def to_dict(self) -> dict[str, Any]:
        """Alias for :meth:`batch_report`."""
        return self.batch_report()

    def to_json(self, *, indent: int = 2, ensure_ascii: bool = False) -> str:
        """Serialize the batch report to JSON."""
        return json.dumps(self.batch_report(),
                          indent=indent,
                          ensure_ascii=ensure_ascii,
                          default=str)

    # endregion reporting


def format_notification(report: Mapping[str, Any]) -> str:
    """Render the warehouse operator notification (通知) from a report.

    The message leads with the batch verdict and then lists each foreach
    occurrence by its actual position plus serial, so duplicate serials can
    never be confused. Every rejection names the unique source error, the
    handling group that wrote the ticket and the level that decided to
    continue; recovered files show the real failed-then-success attempts.
    """
    lines: list[str] = []
    batch = report.get('batch') or report.get('root_pipeline') or 'batch'
    total = report.get('total_occurrences', 0)
    valid = report.get('valid_delivered', 0)
    rejected = report.get('rejected_count', 0)
    verdict = report.get('verdict', '')

    lines.append(
        f'【夜间批次校验经过】批次 {batch}：共 {total} 张源文件，'
        f'交出有效文件 {valid} 张，退件 {rejected} 张（结论：{verdict}）。')

    for occurrence in report.get('occurrences', []):
        index = occurrence.get('index')
        serial = occurrence.get('serial')
        location = occurrence.get('location') or {}
        locator = (
            f"{location.get('pipeline') or report.get('root_pipeline')}"
            f"::{location.get('group') or '?'}"
            f"::{location.get('step') or '?'}")
        line_no = location.get('line')
        position = f'foreach 实际位置 #{index}'
        if line_no:
            position += f'（yaml 第 {line_no} 行）'
        lines.append('')
        lines.append(
            f"- 第 {index} 张（流水号 {serial!r}，{position}，定位 {locator}）"
            f"：{occurrence.get('status')}")

        source = occurrence.get('source_error')
        if source:
            lines.append(
                '  源错误（唯一）：'
                f"{source.get('name')}: {source.get('description')} "
                f"[步骤 {source.get('step')}，子调用 {source.get('call_id')}]")

        ticket = occurrence.get('ticket')
        if ticket and ticket.get('written'):
            lines.append(
                f"  补件票：已写 {ticket.get('ticket_id') or ''}"
                f"（{ticket.get('path') or '路径见记录'}）；"
                f"由处理组 {ticket.get('group') or '?'} 触发，"
                f"对应退件原因：{ticket.get('reason') or ''}")
        elif occurrence.get('failure_group'):
            group = occurrence['failure_group'].get('group')
            lines.append(f"  补件票：由处理组 {group} 触发（未记录到票事件）。")

        ticket_error = occurrence.get('ticket_write_error')
        if ticket_error:
            lines.append(
                '  补件票步骤自身报错（挂在引发票的源错误之下，'
                '不替换原退件原因）：'
                f"{ticket_error.get('name')}: {ticket_error.get('description')}"
                f" [parent_error_id={ticket_error.get('parent_error_id')}]")

        attempts = occurrence.get('attempts') or []
        failed_attempts = [a for a in attempts if a.get('status') == 'failed']
        success_attempts = [a for a in attempts if a.get('status') == 'success']
        if failed_attempts:
            for attempt in failed_attempts:
                retry_note = '将重试' if attempt.get('will_retry') else '不再重试'
                lines.append(
                    f"  尝试 {attempt.get('attempt')} 失败（{retry_note}）："
                    f"{attempt.get('error_name')}: "
                    f"{attempt.get('error_message')}")
        if success_attempts:
            lines.append(
                f"  尝试 {success_attempts[-1].get('attempt')} 成功："
                '拿到有效文件，本张不算已退件。')
        elif occurrence.get('retry_succeeded'):
            lines.append('  重试后成功：拿到有效文件，本张不算已退件。')

        continue_decision = occurrence.get('continue_decision')
        if continue_decision:
            lines.append(
                '  继续决定：'
                f"{continue_decision.get('level')} 层 "
                f"{continue_decision.get('step')} 选择 "
                f"{continue_decision.get('action')}"
                f"（swallowed={continue_decision.get('swallowed')}），"
                '本轮后续位置继续执行。')

        path = occurrence.get('propagation_path') or []
        if len(path) > 1:
            chain = ' -> '.join(
                f"{node.get('pipeline')}({node.get('call_id')}"
                f",{node.get('context_mode')})" for node in path)
            lines.append(f'  调用关联链：{chain}')

    lines.append('')
    if total == 0:
        lines.append(
            f'批次结论：本批没有 foreach 源文件位置（结论：{verdict}）。')
    elif report.get('all_delivered_valid'):
        lines.append('批次结论：当前批所有源文件最终都交出了有效文件。')
    elif rejected:
        lines.append(
            f'批次结论：当前批结束时有 {rejected} 张退件未交出有效文件，'
            f'{valid} 张已交出有效文件；明细见 validation-trace.json。')
    else:
        lines.append('批次结论：批次异常中止，未完成全部位置。')

    return '\n'.join(lines)


# region compatibility aliases

# The ledger is the natural "trace recorder" / "audit trail" object.
Trace = RunTrace
TraceRecorder = RunTrace
Tracer = RunTrace
AuditTrail = RunTrace
ExecutionTrace = RunTrace
BatchTrace = RunTrace

get_tracer = get_trace
get_audit_trail = get_trace
current_trace = get_active_trace

# endregion compatibility aliases
