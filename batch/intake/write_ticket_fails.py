"""Variant ticket step that itself fails while writing the supplement ticket.

Used by the ticket-error fixture pipeline. The runner records this step's
error inside the active failure-group scope, so the trace nests it under the
error that triggered the ticket instead of replacing the original rejection
reason. pypyr's failure-group runner logs and swallows handler errors, and the
original source error is still re-raised afterwards.
"""
from __future__ import annotations

import logging

from batch.intake.errors import SupplementTicketWriteError

logger = logging.getLogger(__name__)


def run_step(context):
    """Always fail to write the ticket, simulating a ticket-store outage."""
    receipt = context.get('receipt')
    if isinstance(receipt, dict):
        serial = receipt.get('serial')
    else:
        serial = receipt

    logger.error('补件票写入步骤即将报错：流水号 %s', serial)
    raise SupplementTicketWriteError(
        f'补件票写入步骤自身报错：票证存储不可写（流水号 {serial!r}）。'
        '该错误应挂在引发补件票的源错误之下，不得替换原退件原因。')
