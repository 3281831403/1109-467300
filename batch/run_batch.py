#!/usr/bin/env python3
"""Run the GSB1109-PERSONAL-41870 nightly intake batch.

Activates the pypyr trace ledger for the whole batch (including the
independent-context child pype calls), runs
``batch/pipelines/nightly-batch.yaml`` and prints the warehouse notification.

Usage:
    .venv/bin/python batch/run_batch.py [output_dir]

The optional output directory defaults to ``batch/out``. The driver returns
the batch report dictionary for programmatic use.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pypyr.pipelinerunner import run  # noqa: E402


def main(output_dir: str | Path | None = None):
    """Run the nightly batch and print its notification."""
    out_dir = Path(output_dir) if output_dir else ROOT / 'batch' / 'out'

    context = run(
        'batch/pipelines/nightly-batch',
        py_dir=str(ROOT),
        trace=True,
        dict_in={
            'reportDir': str(out_dir),
            'ticketDir': str(out_dir / 'tickets'),
        })

    notification = context['batchNotification']
    print(notification)
    print(f'\nTrace ledger: {context["validationTracePath"]}')
    print(f'Notification: {context["notificationPath"]}')
    return context['batchReport']


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else None)
