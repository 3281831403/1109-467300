#!/usr/bin/env bash
# End-to-end reproduction for GSB1109-PERSONAL-62766.
# Regenerates the two worked cases (prompt A/B/O/P/C oracle and the real
# pysheds D-infinity split case), runs the test suite and prints the
# two-issuance queries that answer the task.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY=".venv/bin/python"

echo "== [0/6] environment =="
"$PY" --version
"$PY" -c "import pysheds, rasterio, numpy; print('pysheds', pysheds.__version__, '| rasterio', rasterio.__version__, '| numpy', numpy.__version__)"

echo "== [1/6] regenerate pysheds D-infinity fixture from data/dem.tif =="
"$PY" tools/make_dinf_fixture.py

echo "== [2/6] prompt example: first issuance V1 (reads complete incoming bundle) =="
rm -rf runs/prompt_example
"$PY" -m rainreplay.cli first \
  --bundle case/prompt_example/incoming \
  --out runs/prompt_example/v1 \
  --issuance V1 --label "首版原签发"

echo "== [3/6] prompt example: correction CORR-A-01 from V1 receipts only -> V2 =="
"$PY" -m rainreplay.cli correct \
  --previous runs/prompt_example/v1 \
  --corrections case/prompt_example/corrections/corr_A_no_rain.json \
  --out runs/prompt_example/v2 \
  --issuance V2 --label "更正签发-A无入雨" \
  --combined-db runs/prompt_example/attachments.sqlite

echo "== [4/6] pysheds D-infinity split case: V1 + correction D 10 -> 4 =="
rm -rf runs/dinf_pysheds
"$PY" -m rainreplay.cli first \
  --bundle case/dinf_pysheds/incoming \
  --out runs/dinf_pysheds/v1 \
  --issuance V1 --label "D-infinity首版"
"$PY" -m rainreplay.cli correct \
  --previous runs/dinf_pysheds/v1 \
  --corrections case/dinf_pysheds/corrections/corr_D_10_to_4.json \
  --out runs/dinf_pysheds/v2 \
  --issuance V2 --label "D更正10to4" \
  --combined-db runs/dinf_pysheds/attachments.sqlite

echo "== [5/6] test suite =="
"$PY" -m pytest rainreplay/tests -q

echo "== [6/6] key attachment queries (prompt case, two issuances) =="
echo "--- two-issuance source/port/minute comparison ---"
"$PY" -m rainreplay.cli compare --db runs/prompt_example/attachments.sqlite
echo "--- state at minute 2 (V1: A signed O; B in transit O->P) ---"
"$PY" -m rainreplay.cli state-at --db runs/prompt_example/attachments.sqlite --minute 2
echo "--- signings for source B across both issuances ---"
"$PY" -m rainreplay.cli query-signings --db runs/prompt_example/attachments.sqlite --source B
echo "--- edge e_OP handovers across both issuances ---"
"$PY" -m rainreplay.cli edge-handovers --db runs/prompt_example/attachments.sqlite --edge e_OP
echo "--- diff report path ---"
echo "runs/prompt_example/v2/diff/diff_report.md"
echo "DEMO OK"
