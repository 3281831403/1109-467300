"""Child custom failure-group step: write the supplement ticket (补件票).

Runs inside the child pipeline's ``write-ticket`` failure group after the
source validation error. It writes one ticket JSON artifact named with the
foreach occurrence index (so duplicate serials such as two ``P7`` entries
still map to the exact foreach position), appends to
``context['supplementTickets']`` and records a ``ticket`` event in the trace
ledger correlated with the triggering source error and handling group.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from batch.intake.errors import ReceiptFormatError  # noqa: F401
from pypyr.trace import get_active_trace, record_ticket

logger = logging.getLogger(__name__)

TICKET_GROUP = 'write-ticket'


def _receipt_descriptor(context):
    receipt = context.get('receipt')
    if isinstance(receipt, dict):
        return receipt
    return {'serial': receipt}


def run_step(context):
    """Write the supplement ticket for the rejected receipt."""
    receipt = _receipt_descriptor(context)
    serial = receipt.get('serial')

    trace = get_active_trace()
    occurrence = trace.current_occurrence if trace is not None else None
    occurrence_index = occurrence['index'] if occurrence is not None else None

    run_errors = context.get('runErrors', [])
    source_error = run_errors[0] if run_errors else {}
    reason = source_error.get('description') or '回执格式校验未通过。'
    source_error_name = source_error.get('name') or 'Error'

    index_suffix = f'-foreach-{occurrence_index}' if occurrence_index else ''
    ticket_id = f'TICKET-{serial}{index_suffix}'
    ticket_dir = Path(context.get('ticketDir', 'batch/out/tickets'))
    ticket_dir.mkdir(parents=True, exist_ok=True)
    ticket_path = ticket_dir / f'ticket-{serial}{index_suffix}.json'

    ticket = {
        'ticketId': ticket_id,
        'serial': serial,
        'foreachIndex': occurrence_index,
        'source': receipt.get('source'),
        'triggerGroup': TICKET_GROUP,
        'sourceErrorName': source_error_name,
        'reason': reason,
    }
    ticket_path.write_text(
        json.dumps(ticket, ensure_ascii=False, indent=2), encoding='utf-8')

    context.setdefault('supplementTickets', []).append(ticket)
    context['lastTicket'] = ticket

    record_ticket(ticket_id=ticket_id,
                  serial=serial,
                  path=str(ticket_path),
                  group=TICKET_GROUP,
                  reason=reason,
                  source_error_name=source_error_name)

    logger.notify(
        '已由子流程自定义失败组 %s 为流水号 %s 的 foreach 位置 #%s '
        '写补件票 %s（原因：%s）。',
        TICKET_GROUP, serial, occurrence_index, ticket_id, reason)

    return ticket
