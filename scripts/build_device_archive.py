#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the pyfdt device archive for GSB1109-PERSONAL-62750.

Writes:
  scenarios/gsb1109-62750-device.dtb   (DTB with /memreserve/ header table + tree)
  scenarios/gsb1109-62750-device.json  (pyfdt JSON view, see JSONDeviceTree.md)

Run from the repository root:  .venv/bin/python scripts/build_device_archive.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from slotreview.archive import DEFAULT_DTB, DEFAULT_JSON, write_device_archive  # noqa: E402


def main() -> int:
    dtb_path, json_path = write_device_archive(DEFAULT_DTB, DEFAULT_JSON)
    print("wrote %s (%d bytes)" % (dtb_path, dtb_path.stat().st_size))
    if json_path is not None:
        print("wrote %s (%d bytes)" % (json_path, json_path.stat().st_size))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
