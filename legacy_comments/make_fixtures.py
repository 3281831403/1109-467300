#!/usr/bin/env python3
"""Build the legacy SGF fixtures and their archive sheets (归档单).

The fixtures reproduce the three documented defects of the old cataloguing
machine, which wrote comment text in the registered Japanese encoding
(Shift_JIS) and, from some point on, stopped escaping multibyte trail bytes:

  1. a trail byte can be 0x5D (']'), e.g. ゾ = 83 5D -- a naive cut at the
     bracket lets the following bytes parse as another property;
  2. a trail byte can be 0x5C ('\\'), e.g. ソ = 83 5C -- a naive reader eats
     the bracket that really closes the comment;
  3. a genuinely escaped ']' (backslash + 0x5D) also occurs, so no global
     backslash rewrite can be correct.

game_a.sgf  -- a midway-switch file: the first comment is still properly
               escaped, later comments are not.  It has two-level variations
               with moves and comments on both levels.  The archive sheet
               pins it down to a unique interpretation.

game_b.sgf  -- the two readings agree on everything the sheet signs and
               diverge only at unsigned comments: filed for review.
"""

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")


def sjis(text):
    return text.encode("shift_jis")


def sgf_escape(bb):
    """Proper SGF escaping of raw value bytes (backslash and ']')."""
    return bb.replace(b"\\", b"\\\\").replace(b"]", b"\\]")


def build_game_a():
    parts = []
    parts.append(b"(;FF[4]GM[1]SZ[19]CA[SHIFT_JIS]")
    parts.append(b"PB[" + sjis("山田") + b"]PW[" + sjis("佐藤") + b"]")
    # Escaped region: the machine was still escaping.  The comment holds an
    # escaped trail-']' character (ゾ -> 83 5C 5D) and a genuinely escaped
    # literal ']' (the closing bracket of "[図3]").
    parts.append(b";B[pd]C[" + sgf_escape(sjis("序盤のゾ形[図3]を参照")) + b"]")
    # --- the machine switches to unescaped trail bytes around here ---
    # ソ written raw (83 5C) just before the real closing bracket.
    parts.append(b";W[dd]C[" + sjis("このソ") + b"]")
    # ゾ written raw (83 5D); the trailing "B[" is bait: after a naive cut at
    # the 5D the bytes read as a spurious B property.
    parts.append(b";B[pp]C[" + sjis("形はゾ") + b"B[" + sjis("手") + b"]")
    parts.append(b";W[qq]")
    # Two-level variations, moves and comments on both levels.
    parts.append(b"(;B[rr]C[" + sjis("分岐ソ") + b"]")
    parts.append(b"(;W[ss]C[" + sjis("深いゾ") + b"];B[sr])")
    parts.append(b"(;W[rs]))")
    parts.append(b"(;B[qn])")
    parts.append(b")")
    return b"".join(parts)


def build_game_b():
    parts = []
    parts.append(b"(;FF[4]GM[1]SZ[19]CA[SHIFT_JIS]")
    parts.append(b";B[pd];W[dd]")
    # ソ (83 5C) right before the real closing bracket: the escaped reading
    # swallows "];C[" into this comment, the unescaped reading does not.
    parts.append(b";B[pp]C[" + sjis("確かにこのソ") + b"]")
    parts.append(b";C[" + sjis("続きのメモ") + b"]")
    parts.append(b")")
    return b"".join(parts)


GAME_A_SHEET = {
    "file": "game_a.sgf",
    "registered_encoding": "shift_jis",
    "allowed_patterns": ["whole-file-unescaped", "midway-switch"],
    "affected_trail_bytes": ["5c", "5d"],
    "signed": {
        "nodes": [
            {"path": [], "properties": ["FF", "GM", "SZ", "CA", "PB", "PW"]},
            {"path": [0], "move": ["B", "pd"], "properties": ["B", "C"]},
            {"path": [0, 0], "move": ["W", "dd"], "properties": ["W", "C"]},
            {"path": [0, 0, 0], "move": ["B", "pp"], "properties": ["B", "C"]},
            {"path": [0, 0, 0, 0], "move": ["W", "qq"], "properties": ["W"]},
            {"path": [0, 0, 0, 0, 0], "move": ["B", "rr"],
             "properties": ["B", "C"]},
            {"path": [0, 0, 0, 0, 0, 0], "move": ["W", "ss"],
             "properties": ["W", "C"]},
            {"path": [0, 0, 0, 0, 0, 0, 0], "move": ["B", "sr"],
             "properties": ["B"]},
            {"path": [0, 0, 0, 0, 0, 1], "move": ["W", "rs"],
             "properties": ["W"]},
            {"path": [0, 0, 0, 0, 1], "move": ["B", "qn"],
             "properties": ["B"]},
        ],
        "relations": [
            {"type": "child_of", "parent": [], "child": [0]},
            {"type": "child_of", "parent": [0], "child": [0, 0]},
            {"type": "child_of", "parent": [0, 0], "child": [0, 0, 0]},
            {"type": "child_of", "parent": [0, 0, 0], "child": [0, 0, 0, 0]},
            {"type": "child_of", "parent": [0, 0, 0, 0],
             "child": [0, 0, 0, 0, 0]},
            {"type": "child_of", "parent": [0, 0, 0, 0],
             "child": [0, 0, 0, 0, 1]},
            {"type": "child_of", "parent": [0, 0, 0, 0, 0],
             "child": [0, 0, 0, 0, 0, 0]},
            {"type": "child_of", "parent": [0, 0, 0, 0, 0],
             "child": [0, 0, 0, 0, 0, 1]},
            {"type": "child_of", "parent": [0, 0, 0, 0, 0, 0],
             "child": [0, 0, 0, 0, 0, 0, 0]},
            {"type": "child_count", "path": [0, 0, 0, 0], "count": 2},
            {"type": "child_count", "path": [0, 0, 0, 0, 0], "count": 2},
            {"type": "child_count", "path": [0, 0, 0, 0, 0, 0], "count": 1},
            {"type": "child_count", "path": [0, 0, 0, 0, 1], "count": 0},
        ],
    },
}

GAME_B_SHEET = {
    "file": "game_b.sgf",
    "registered_encoding": "shift_jis",
    "allowed_patterns": ["whole-file-unescaped", "midway-switch"],
    "affected_trail_bytes": ["5c", "5d"],
    "signed": {
        "nodes": [
            {"path": [], "properties": ["FF", "GM", "SZ", "CA"]},
            {"path": [0], "move": ["B", "pd"], "properties": ["B"]},
            {"path": [0, 0], "move": ["W", "dd"], "properties": ["W"]},
            {"path": [0, 0, 0], "move": ["B", "pp"],
             "properties": ["B", "C"]},
        ],
        "relations": [
            {"type": "child_of", "parent": [], "child": [0]},
            {"type": "child_of", "parent": [0], "child": [0, 0]},
            {"type": "child_of", "parent": [0, 0], "child": [0, 0, 0]},
            {"type": "child_count", "path": [0, 0], "count": 1},
        ],
    },
}


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    games = [("game_a", build_game_a(), GAME_A_SHEET),
             ("game_b", build_game_b(), GAME_B_SHEET)]
    for name, data, sheet in games:
        sgf_path = os.path.join(DATA_DIR, name + ".sgf")
        with open(sgf_path, "wb") as f:
            f.write(data)
        sheet_path = os.path.join(DATA_DIR, name + ".sheet.json")
        with open(sheet_path, "w", encoding="utf-8") as f:
            json.dump(sheet, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print("wrote %s (%d bytes) and its archive sheet"
              % (sgf_path, len(data)))


if __name__ == "__main__":
    main()
