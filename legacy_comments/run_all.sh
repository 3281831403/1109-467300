#!/bin/sh
# Regenerate the legacy fixtures and run the whole tidy + verify pipeline.
set -e
cd "$(dirname "$0")/.."
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
"$PY" legacy_comments/make_fixtures.py
"$PY" legacy_comments/tidy_legacy_comments.py \
    legacy_comments/data/game_a.sheet.json \
    legacy_comments/data/game_b.sheet.json \
    --outdir legacy_comments/out
