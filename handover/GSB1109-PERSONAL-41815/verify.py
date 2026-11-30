#!/usr/bin/env python3
"""Recompute the GSB1109-PERSONAL-41815 handover with the caller's parser.

The caller's read parameters are the stdlib ``ConfigParser`` defaults with
``strict=True`` (the default), the default ``optionxform`` (``str.lower``) and
``ExtendedInterpolation``. Each piece is fed to the *same* parser object, in
order, so a later piece overrides an earlier one.

Run from the workspace root::

    .venv/bin/python handover/GSB1109-PERSONAL-41815/verify.py
"""

from __future__ import annotations

import sys
from configparser import ConfigParser, ExtendedInterpolation
from pathlib import Path

BASE = Path(__file__).resolve().parent


def caller_parser() -> ConfigParser:
    parser = ConfigParser(strict=True, interpolation=ExtendedInterpolation())
    parser.optionxform = str.lower
    return parser


def read_pieces(directory: Path) -> ConfigParser:
    parser = caller_parser()
    for piece in sorted(directory.glob("piece-*.ini")):
        parser.read_string(piece.read_text(), source=str(piece))
    return parser


def probe(parser: ConfigParser) -> dict[str, str]:
    """Read the shift values the manifest asks for."""
    seen: dict[str, str] = {}
    for section, option in (
        ("pump", "path"),
        ("pump", "archive"),
        ("dock", "path"),
        ("log", "source"),
    ):
        if parser.has_section(section) and parser.has_option(section, option):
            seen[f"{section}.{option}"] = parser.get(section, option)
    return seen


def main() -> int:
    failed = False
    for case in ("core", "extended"):
        directory = BASE / case
        source = (directory / "source.ini").read_text()
        print(f"== {case} ==")

        whole = caller_parser()
        try:
            whole.read_string(source, source=str(directory / "source.ini"))
        except Exception as exc:  # noqa: BLE001 - report the exact failure
            print(f"whole volume: {type(exc).__name__}: {exc}".replace("\n", "\n  "))
        else:
            failed = True
            print("whole volume: unexpectedly readable")

        pieces = sorted(directory.glob("piece-*.ini"))
        parser = caller_parser()
        for index, piece in enumerate(pieces, start=1):
            parser.read_string(piece.read_text(), source=str(piece))
            print(f"after piece {index} ({piece.name}):")
            for key, value in probe(parser).items():
                print(f"  {key} = {value!r}")

        print(f"piece count: {len(pieces)}")
        print()

        # The values the manifest requires.
        required = {
            "core": {
                "after 1": {"pump.path": "in\nnorth"},
                "after 2": {
                    "pump.path": "retry\neast",
                    "pump.archive": "retry\neast",
                },
            },
            "extended": {
                "after 1": {"pump.path": "in\nnorth", "dock.path": "west\nberth"},
                "after 2": {
                    "pump.path": "retry\neast",
                    "pump.archive": "retry\neast",
                    "dock.path": "west\nberth",
                    "log.source": "west\nberth",
                },
            },
        }[case]
        parser = caller_parser()
        for index, piece in enumerate(pieces, start=1):
            parser.read_string(piece.read_text(), source=str(piece))
            expected = required.get(f"after {index}", {})
            actual = probe(parser)
            for key, value in expected.items():
                if actual.get(key) != value:
                    failed = True
                    print(f"MISMATCH {case} after piece {index}: {key}")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
