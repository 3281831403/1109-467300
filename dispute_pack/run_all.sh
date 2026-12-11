#!/usr/bin/env bash
# Datatest 争议包最小披露 —— 一键独立复跑入口。
# 从任意目录执行：bash /home/zq/feedback/uidreczz28k65fJbR75/dispute_pack/run_all.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
PYTHON_BIN="${PYTHON:-python3}"

cd "${REPO_ROOT}"
echo "[run_all] repo root: ${REPO_ROOT}"
echo "[run_all] python: $(${PYTHON_BIN} --version 2>&1)"
echo "[run_all] 独立复跑 + 重新生成 artifacts/disclosure 出件 ..."
exec "${PYTHON_BIN}" "${SCRIPT_DIR}/recheck.py" "$@"
