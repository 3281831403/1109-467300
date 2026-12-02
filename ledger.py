#!/usr/bin/env python3
"""Convenience entry point: build the machine-coordinate movement ledger.

Usage:
    python ledger.py path/to/record.gcode --format json
    python ledger.py path/to/record.gcode -o ledger.csv
"""

from gcodeparser.ledger import main

if __name__ == "__main__":
    raise SystemExit(main())
