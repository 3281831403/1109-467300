"""Generic answer entry point aliasing the GSB1109-PERSONAL-59507 solution.

Canonical implementation: :mod:`solution`.
"""

from solution import *  # noqa: F401,F403
from solution import main, run_scenario  # noqa: F401

if __name__ == "__main__":
    raise SystemExit(main())
