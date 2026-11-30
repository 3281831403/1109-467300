#!/usr/bin/env python3
"""Show what every candidate cut point does under the caller's parser.

This is the audit trail behind ``README.md``. It tries the manifest's two
allowed cuts on the core volume, with and without the added section header,
and prints the exact exception or the values each variant delivers.

Run from the workspace root::

    .venv/bin/python handover/GSB1109-PERSONAL-41815/cuts.py
"""

from __future__ import annotations

import json
from configparser import ConfigParser, ExtendedInterpolation
from pathlib import Path

BASE = Path(__file__).resolve().parent


def caller_parser() -> ConfigParser:
    parser = ConfigParser(strict=True, interpolation=ExtendedInterpolation())
    parser.optionxform = str.lower
    return parser


def dump(parser: ConfigParser) -> dict[str, str]:
    return {
        f"{section}.{option}": parser.get(section, option)
        for section in parser.sections()
        for option in parser.options(section)
    }


def attempt(label: str, pieces: list[str]) -> dict[str, object]:
    parser = caller_parser()
    record: dict[str, object] = {"variant": label, "pieces": []}
    for index, piece in enumerate(pieces, start=1):
        entry: dict[str, object] = {"piece": index, "text": piece}
        try:
            parser.read_string(piece, source=f"piece-{index}")
        except Exception as exc:  # noqa: BLE001 - record the exact failure
            entry["error"] = f"{type(exc).__name__}: {exc}".replace("\n", " | ")
            record["pieces"].append(entry)
            break
        entry["values"] = dump(parser)
        record["pieces"].append(entry)
    return record


def main() -> None:
    core = (BASE / "core" / "source.ini").read_text().splitlines(keepends=True)
    extended = (BASE / "extended" / "source.ini").read_text().splitlines(keepends=True)
    results = [
        attempt(
            "core: cut before north (line 3), no added header",
            ["".join(core[:2]), "".join(core[2:])],
        ),
        attempt(
            "core: cut before north (line 3), added [pump]",
            ["".join(core[:2]), "[pump]\n" + "".join(core[2:])],
        ),
        attempt(
            "core: cut before second path (line 4), added [pump]",
            ["".join(core[:3]), "[pump]\n" + "".join(core[3:])],
        ),
        attempt(
            "core: whole volume",
            ["".join(core)],
        ),
        attempt(
            "extended: cut before second path (line 10), no added header",
            ["".join(extended[:9]), "".join(extended[9:])],
        ),
        attempt(
            "extended: cut before second path (line 10), added [pump]",
            ["".join(extended[:9]), "[pump]\n" + "".join(extended[9:])],
        ),
    ]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
