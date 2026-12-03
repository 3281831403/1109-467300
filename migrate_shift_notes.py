#!/usr/bin/env python3
"""Root entry point for the shift-export handover check-and-rewrite pass.

Usage:
    python3 migrate_shift_notes.py handover_tables/GSB1109-PERSONAL-59412.json

This is a thin wrapper around ``python -m shift_handover``; see
``shift_handover/README.md`` for the handover table schema and report format.
"""

from shift_handover.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
