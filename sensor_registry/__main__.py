# -*- coding: utf-8 -*-
"""Allow ``python -m sensor_registry``."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
