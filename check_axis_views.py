#!/usr/bin/env python3
"""Convenience entry point for the axis-view layout checker.

Equivalent to ``python -m axisview_check.cli``; see ``axisview_check/README.md``
and ``evidence/REPORT.md`` for the full workflow and the verified verdicts.

Examples
--------
python check_axis_views.py header evidence/tsc_main/device_tsc.npy
python check_axis_views.py verify scenarios/manifest_tsc_main.json \
    --out evidence/results/manifest_tsc_main.result.json
python check_axis_views.py matrix scenarios/manifest_control_s1.json
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from axisview_check.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
