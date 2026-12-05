#!/usr/bin/env bash
# Rebuild the GSB1109-PERSONAL-62748 review package, solve the minimum
# attachment count, run the two-endpoint reopen verification and the
# acceptance test suite.  Safe to re-run; all artifacts are deterministic.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

if [[ -n "${PYTHON:-}" ]]; then
  PY="$PYTHON"
elif [[ -x "$HERE/../.venv/bin/python" ]]; then
  PY="$HERE/../.venv/bin/python"
else
  PY="$(command -v python3)"
fi

echo "== using interpreter: $PY"
"$PY" build_package.py
"$PY" solve.py
"$PY" verify_reopen.py
"$PY" -m pytest tests -q
echo "== all stages completed successfully"
