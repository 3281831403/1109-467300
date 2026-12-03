#!/usr/bin/env python3
"""One-command entry point for the GSB1109-PERSONAL-59434 acceptance report.

Runs the ordered acceptance-row engine over both fixture channels
(ordinary XBRL XML and inline XBRL HTML), applies the correction cycle and
writes the re-readable artifacts to ``acceptance-output/``::

    python run_acceptance_report.py
    python run_acceptance_report.py --output-dir /path/to/out

The pytest suite verifies every rule in the hand-off narrative::

    pytest tests/test_acceptance_report.py
"""

from xbrl.acceptance.runner import main

if __name__ == "__main__":
    raise SystemExit(main())
