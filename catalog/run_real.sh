#!/usr/bin/env bash
# Run the GSB1109-PERSONAL-59423 two-board catalog merge on the REAL fixtures.
#
# Usage:
#   catalog/run_real.sh <handover.json> [board_a.dtb] [board_b.dtb] [out_dir]
#
# The handover JSON follows catalog/README.md schema and may record
# boards.A.dtb / boards.B.dtb (paths relative to the handover file).  Board
# paths may also be supplied as arguments or via GSB_BOARD_A_DTB /
# GSB_BOARD_B_DTB / GSB_HANDOVER.
#
# Outputs land in <out_dir> (default: workspace/deliverables):
#   merged.dtb (pyfdt-reopenable), merged.dts, source-table.csv/.json,
#   conflicts.md/.json, unresolved-references.json, order-check.json,
#   run-summary.json
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WS="$(cd "$SCRIPT_DIR/.." && pwd)"
PY="$WS/.venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3)"
fi

HANDOVER="${1:-$WS/catalog/handover.real.json}"
BOARD_A="${2:-${GSB_BOARD_A_DTB:-}}"
BOARD_B="${3:-${GSB_BOARD_B_DTB:-}}"
OUT_DIR="${4:-$WS/deliverables}"

if [ ! -f "$HANDOVER" ]; then
  echo "handover manifest not found: $HANDOVER" >&2
  echo "Map the real 交接单/合作单 into the schema in catalog/README.md" >&2
  echo "(template: catalog/selftest_fixtures/handover.selftest.json)" >&2
  exit 2
fi

ARGS=(--handover "$HANDOVER" --out-dir "$OUT_DIR")
[ -n "$BOARD_A" ] && ARGS+=(--board-a "$BOARD_A")
[ -n "$BOARD_B" ] && ARGS+=(--board-b "$BOARD_B")

cd "$WS"
echo "Using interpreter: $PY"
exec "$PY" "$WS/catalog/dtb_catalog_merge.py" "${ARGS[@]}"
