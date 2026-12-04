#!/usr/bin/env python3
"""Conventional root verification entry point.

Runs the ordinary-KML/XML acceptance checks implemented in
``verify_reading_merge.py`` (fixed public declaration, every schemaUrl
resolving, per-track real arrays, source fields, conflict/replacement ticket
states and swapped-order equivalence).  Exits non-zero if any check fails.
"""

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from verify_reading_merge import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
