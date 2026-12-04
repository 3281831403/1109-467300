#!/usr/bin/env python3
"""Entry point for the survey ``reading`` KML reconciliation merge.

Examples
--------
Run with the shipped fixtures (writes ``output/merged.kml`` and a report)::

    python solve.py

Merge an external bundle with explicit contract/tickets/policies::

    python solve.py /path/to/source_kml_dir /path/to/merged.kml \
        --contract contract.json --tickets tickets.json --policies policies.json

The canonical implementation lives in :mod:`simplekml.reading` and builds the
merged document through simplekml's SchemaData/ExtendedData writing layer.
"""

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from simplekml.reading import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
