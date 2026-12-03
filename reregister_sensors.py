#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Convenience launcher for the sensor BER re-registration tool.

Usage:
    python reregister_sensors.py demo
    python reregister_sensors.py analyze examples/sensor-cabinet
    python reregister_sensors.py inspect examples/sensor-cabinet/cabinet.ber

Works with the workspace ``.venv`` (python-asn1 installed editable from
``src/``) or any interpreter that has python-asn1 importable; the ``src``
directory is added to ``sys.path`` as a fallback.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
for path in (str(ROOT), str(SRC)):
    if path not in sys.path:
        sys.path.insert(0, path)

from sensor_registry.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
