"""Shared child validation step for the nightly receipt batch.

The same child pype and the same step serve every foreach source file. The
behaviour is driven by the receipt descriptor passed as the child ``receipt``
argument (the formatted foreach item ``i``):

- ``case: format`` raises :class:`ReceiptFormatError` on the first attempt.
  The pipeline's retry ``retryOn`` list only names the temporary error, so
  this error is not retried and flows straight into the child custom failure
  group that writes the supplement ticket.
- ``case: transient`` raises :class:`RetryableReceiptError` on attempt 1
  (``retryCounter == 1``); the retry decorator retries for real and attempt 2
  validates the file and records a ``validatedFile`` in the child context.
"""
from __future__ import annotations

import logging

from batch.intake.errors import ReceiptFormatError, RetryableReceiptError

logger = logging.getLogger(__name__)


def _receipt_descriptor(context):
    receipt = context['receipt']
    if isinstance(receipt, dict):
        return receipt
    # Scalar foreach items (e.g. the literal serial 'P7') are the serial.
    return {'serial': receipt, 'case': 'format'}


def run_step(context):
    """Validate the current receipt descriptor in ``context['receipt']``."""
    receipt = _receipt_descriptor(context)
    serial = receipt.get('serial')
    case = receipt.get('case', 'format')

    if case == 'format':
        raise ReceiptFormatError(
            f'回执流水号 {serial!r} 格式错误：源文件缺少必填校验字段，'
            '退回并要求补件。')

    if case == 'transient':
        attempt = int(context.get('retryCounter', 0) or 0)
        if attempt < 2:
            raise RetryableReceiptError(
                f'回执流水号 {serial!r} 校验服务临时不可用'
                f'（可重试临时错误，第 {attempt} 次尝试）。')

        validated_file = {
            'serial': serial,
            'source': receipt.get('source'),
            'status': 'valid',
            'attempts': attempt,
        }
        context['validatedFile'] = validated_file
        logger.notify(
            '回执流水号 %s 第 %s 次校验通过，已交出有效文件 %s。',
            serial, attempt, receipt.get('source'))
        return validated_file

    raise ReceiptFormatError(
        f'回执流水号 {serial!r} 遇到未知校验情形 {case!r}，按格式错误退回。')
