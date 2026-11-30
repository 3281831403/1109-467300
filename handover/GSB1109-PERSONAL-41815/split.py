#!/usr/bin/env python3
"""Split an old collected INI volume with ConfigUpdater.

ConfigUpdater keeps the original key case and line order, so it can parse a
volume that the caller's strict ``ConfigParser`` rejects (``Path`` and ``path``
are the same key after ``optionxform=str.lower``).  The split itself is made on
original line boundaries; the only added line is a copy of the original section
name before the second piece.

Run from the workspace root::

    .venv/bin/python handover/GSB1109-PERSONAL-41815/split.py
"""

from __future__ import annotations

import json
from configparser import ConfigParser, ExtendedInterpolation
from pathlib import Path

from configupdater import ConfigUpdater, Section
from configupdater.block import Block

BASE = Path(__file__).resolve().parent


def caller_parser() -> ConfigParser:
    parser = ConfigParser(strict=True, interpolation=ExtendedInterpolation())
    parser.optionxform = str.lower
    return parser


def annotate(
    container: ConfigUpdater | Section, offset: int
) -> tuple[list[tuple[Block, int, int]], int]:
    """Map every block to its 0-based line span in the original volume."""
    annotated: list[tuple[Block, int, int]] = []
    for block in container.structure:
        start = offset
        offset += len(block.lines)
        annotated.append((block, start, offset - 1))
        if isinstance(block, Section):
            children, offset = annotate(block, offset)
            annotated.extend(children)
    return annotated, offset


def find_second_path(text: str) -> tuple[Section, Block, int, int]:
    updater = ConfigUpdater(strict=True).read_string(text)
    annotated, line_count = annotate(updater, 0)
    source_lines = text.splitlines(keepends=True)
    if line_count != len(source_lines):
        raise RuntimeError(
            f"line map has {line_count} lines, source has {len(source_lines)}"
        )

    try:
        pump = next(
            section for section in updater.section_blocks() if section.name == "pump"
        )
    except StopIteration as exc:
        raise RuntimeError("the volume has no `[pump]` section") from exc

    paths = [
        option
        for option in pump.option_blocks()
        if updater.optionxform(option.raw_key) == "path"
    ]
    if len(paths) < 2:
        raise RuntimeError("the volume has no second `path` assignment in `[pump]`")

    target = paths[1]
    start = next(start for block, start, _ in annotated if block is target)
    pump_start = next(start for block, start, _ in annotated if block is pump)
    return pump, target, start, pump_start


def whole_volume_error(directory: Path) -> str:
    parser = caller_parser()
    try:
        parser.read_string(
            (directory / "source.ini").read_text(), source="source.ini"
        )
    except Exception as exc:  # noqa: BLE001 - the error is the evidence
        return f"{type(exc).__name__}: {exc}".replace("\n", " | ")
    return ""


def readings(directory: Path) -> list[dict[str, object]]:
    parser = caller_parser()
    readings_after: list[dict[str, object]] = []
    for piece in sorted(directory.glob("piece-*.ini")):
        parser.read_string(piece.read_text(), source=str(piece))
        values: dict[str, str] = {}
        for section in parser.sections():
            for option in parser.options(section):
                values[f"{section}.{option}"] = parser.get(section, option)
        readings_after.append({"file": piece.name, "values": values})
    return readings_after


def write_manifest(
    directory: Path, section: Section, target: Block, cut: int, pump_start: int
) -> None:
    source_lines = (directory / "source.ini").read_text().splitlines(keepends=True)
    piece_files = sorted(directory.glob("piece-*.ini"))
    manifest = {
        "caller_parameters": {
            "strict": True,
            "optionxform": "str.lower",
            "interpolation": "ExtendedInterpolation",
            "same_parser_for_all_pieces": True,
        },
        "minimum_pieces": len(piece_files),
        "whole_volume_error": whole_volume_error(directory),
        "cut": {
            "before_source_line": cut + 1,
            "section": section.name,
            "option_raw_key": target.raw_key,
            "occurrence": 2,
        },
        "pieces": [
            {
                "file": piece.name,
                "source_lines": (
                    list(range(1, cut + 1))
                    if piece.name.endswith("01.ini")
                    else list(range(cut + 1, len(source_lines) + 1))
                ),
                "added_header": (
                    None
                    if piece.name.endswith("01.ini")
                    else {
                        "text": f"[{section.name}]",
                        "repeats_source_line": pump_start + 1,
                    }
                ),
            }
            for piece in piece_files
        ],
        "readings_after_piece": readings(directory),
    }
    (directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    )


def split(directory: Path) -> None:
    source = (directory / "source.ini").read_text()
    section, target, cut, pump_start = find_second_path(source)
    lines = source.splitlines(keepends=True)

    first = "".join(lines[:cut])
    second = f"[{section.name}]\n" + "".join(lines[cut:])

    for stale in directory.glob("piece-*.ini"):
        stale.unlink()
    (directory / "piece-01.ini").write_text(first)
    (directory / "piece-02.ini").write_text(second)
    write_manifest(directory, section, target, cut, pump_start)


def main() -> None:
    for case in ("core", "extended"):
        split(BASE / case)
        print(f"wrote {case}/piece-01.ini, {case}/piece-02.ini, {case}/manifest.json")


if __name__ == "__main__":
    main()
