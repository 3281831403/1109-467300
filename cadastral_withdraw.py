#!/usr/bin/env python3
"""Local batch withdrawal entry point for the cadastral Rtree catalog.

Thin launcher for ``python -m rtree.cadastral``; the implementation lives in
``rtree/cadastral.py``.

Example:
    python cadastral_withdraw.py withdraw -c /path/to/catalog -o order.json
"""

from rtree.cadastral import main, withdraw_batch  # noqa: F401

if __name__ == "__main__":
    raise SystemExit(main())
