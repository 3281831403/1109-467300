#!/usr/bin/env python
"""Command line entry point for the legacy BSON archive migration."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bson.archive import main

if __name__ == "__main__":
    raise SystemExit(main())
