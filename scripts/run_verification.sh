#!/usr/bin/env bash
# 一键复现本题核查：重建 VCD 夹具 → 运行核查（含题面断言）→ 运行单元测试。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
if [ ! -x "$PYTHON" ]; then
  PYTHON="$(command -v python3)"
fi
echo "使用 Python: $PYTHON"

echo "== 1/3 生成 VCD 夹具 =="
"$PYTHON" tools/build_fixtures.py

echo "== 2/3 运行完整核查 =="
"$PYTHON" run_audit.py

echo "== 3/3 单元测试 =="
"$PYTHON" -m unittest discover -s tests -v
