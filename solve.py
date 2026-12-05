"""Conventional entry point for the GSB1109-PERSONAL-62715 solution.

Equivalent to ``python qc_shortcode.py``: solves the canonical even-N small
sample, prints the robust maximin grouping report and writes ``answer.json``.
The reusable library and the general archive solver live in ``qc_shortcode.py``.
"""

from qc_shortcode import main

if __name__ == "__main__":
    raise SystemExit(main())
