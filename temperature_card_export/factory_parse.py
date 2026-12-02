#!/usr/bin/env python3
"""Factory-side helper: parse a newly arrived original with the delivered
temperature-card template using the same plain TTP reading method.

Usage:
    python factory_parse.py --template delivery/standalone/temperature_card_export.txt \
        --data originals/probe_type_1_pt100.txt

Only TTP itself is required (``pip install ttp``); the delivered template is
fully self-contained and has no extend/include references.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Parse one temperature-card original with the delivered export.")
    parser.add_argument("--template", required=True, help="Path to temperature_card_export.txt")
    parser.add_argument("--data", required=True, help="Path to the newly arrived original text file")
    parser.add_argument("--indent", type=int, default=2)
    args = parser.parse_args()

    try:
        from ttp import ttp
    except ImportError:
        print("TTP is required on the factory machine: python -m pip install ttp", file=sys.stderr)
        return 3

    template_path = Path(args.template).resolve()
    data_path = Path(args.data).resolve()
    parser_obj = ttp(template=str(template_path), data=str(data_path), log_level="ERROR")
    parser_obj.parse(one=True)
    result = parser_obj.result(structure="dictionary")
    print(json.dumps(result, ensure_ascii=False, indent=args.indent, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
