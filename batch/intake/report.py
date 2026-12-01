"""Final batch report step: persist the validation trace and operator notice.

Runs in the parent batch's ``on_success`` group. The parent foreach call step
swallows per-file rejection decisions, so the batch itself completes and this
step can render the full 校验经过:

- ``validation-trace.json``: the machine-readable ordered ledger + per
  occurrence report, with call correlation and foreach positions.
- ``notification.txt``: the warehouse operator notification that locates each
  validation run, the level that decided to continue and the batch's final
  valid-file outcome - including duplicate serials resolved via foreach index.

The report is also placed in context as ``batchReport`` /
``batchNotification`` for YAML assertions and API callers.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from pypyr.errors import ContextError
from pypyr.trace import format_notification, get_active_trace

logger = logging.getLogger(__name__)

TRACE_FILE_NAME = 'validation-trace.json'
NOTIFICATION_FILE_NAME = 'notification.txt'


def _resolve_trace(context):
    trace = get_active_trace()
    if trace is not None:
        return trace
    context_trace = context.get('runTrace')
    if context_trace is not None and hasattr(context_trace, 'batch_report'):
        return context_trace
    return None


def run_step(context):
    """Build, write and expose the batch validation report and notification."""
    trace = _resolve_trace(context)
    if trace is None:
        raise ContextError(
            'batch.intake.report requires an active pypyr trace session. '
            'Enable it with trace: true in the pipeline yaml, trace=True on '
            'pypyr.pipelinerunner.run, or the PYPYR_TRACE environment variable.')

    report = trace.batch_report()
    notification = format_notification(report)

    report_dir = Path(context.get('reportDir', 'batch/out'))
    report_dir.mkdir(parents=True, exist_ok=True)
    trace_path = report_dir / TRACE_FILE_NAME
    notification_path = report_dir / NOTIFICATION_FILE_NAME

    trace_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str),
        encoding='utf-8')
    notification_path.write_text(notification, encoding='utf-8')

    context['batchReport'] = report
    context['batchNotification'] = notification
    context['validationTracePath'] = str(trace_path)
    context['notificationPath'] = str(notification_path)

    logger.notify(notification)

    return report
