"""Compatibility alias module for the pypyr execution trace / audit ledger.

The canonical implementation lives in :mod:`pypyr.trace` (the batch
validation 校验经过 ledger). This module re-exports the same public surface
under audit-oriented names for callers that prefer ``pypyr.audit``.
"""
from __future__ import annotations

from pypyr.trace import (
    DECISION_PROPAGATE,
    DECISION_RETRY,
    DECISION_SWALLOW,
    ERROR,
    FAILURE_GROUP,
    FOREACH_ITERATION,
    GROUP_END,
    GROUP_START,
    PIPELINE_END,
    PIPELINE_START,
    PYPE_CALL,
    RETRY_ATTEMPT,
    RETRY_SUCCESS,
    STEP_END,
    STEP_START,
    TICKET,
    DECISION,
    AuditTrail,
    BatchTrace,
    ExecutionTrace,
    RunTrace,
    Trace,
    TraceRecorder,
    Tracer,
    close_trace,
    current_trace,
    emit,
    env_enabled,
    extract_serial,
    format_notification,
    get_active_trace,
    get_audit_trail,
    get_trace,
    get_tracer,
    record_ticket,
    reset_traces,
    start_trace,
    trace_session,
)

__all__ = [
    'RunTrace', 'Trace', 'TraceRecorder', 'Tracer', 'AuditTrail',
    'ExecutionTrace', 'BatchTrace',
    'start_trace', 'close_trace', 'trace_session', 'get_active_trace',
    'get_trace', 'get_tracer', 'get_audit_trail', 'current_trace',
    'reset_traces', 'emit', 'record_ticket', 'extract_serial',
    'format_notification', 'env_enabled',
    'PIPELINE_START', 'PIPELINE_END', 'PYPE_CALL', 'GROUP_START',
    'GROUP_END', 'STEP_START', 'STEP_END', 'FOREACH_ITERATION', 'ERROR',
    'RETRY_ATTEMPT', 'RETRY_SUCCESS', 'FAILURE_GROUP', 'TICKET', 'DECISION',
    'DECISION_PROPAGATE', 'DECISION_SWALLOW', 'DECISION_RETRY',
]
