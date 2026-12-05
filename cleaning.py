# -*- coding: utf-8 -*-
"""Root-level entry for the north/south box cleaning task (GSB1109-PERSONAL-62714).

The implementation lives in :mod:`dataflows.processors.box_cleaning` and is
also exported from the :mod:`dataflows` package.  This module is a convenience
re-export so ``import cleaning`` / ``from cleaning import ...`` works when the
acceptance harness drives the workspace from its root.
"""

from dataflows.processors.box_cleaning import (  # noqa: F401
    box_cleaning,
    BoxCleaningEngine,
    BoxCleaningPipeline,
    BoxCleaningProcessor,
    SharedOneShotInput,
    run_box_cleaning,
    clean_box_rows,
    replay_box_timeline,
    tee_one_shot,
    raw_resource_loader,
    normalize_event,
    parse_nonneg_int,
    parse_price,
)

__all__ = [
    'box_cleaning',
    'BoxCleaningEngine',
    'BoxCleaningPipeline',
    'BoxCleaningProcessor',
    'SharedOneShotInput',
    'run_box_cleaning',
    'clean_box_rows',
    'replay_box_timeline',
    'tee_one_shot',
    'normalize_event',
    'parse_nonneg_int',
    'parse_price',
    'run_acceptance',
]


def run_acceptance():
    """Run the narrative acceptance scenario and return its snapshots."""
    from demo_gsb1109 import run_narrative
    return run_narrative()
