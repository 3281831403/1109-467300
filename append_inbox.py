#!/usr/bin/env python3
"""Convenience entry point for the sealed-TOML append planner.

Usage:
    python append_inbox.py --toml sealed.toml --approvals approvals.json \
        [--report report.json] [--write augmented.toml] [--strict]

The planner itself lives in ``tomli_w.append`` and is also available as
``python -m tomli_w.append``.
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from tomli_w.append import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
