#!/usr/bin/env bash
# GSB1109-PERSONAL-62785 — 一键复验：进程内旧/新链路等价证明 + 本机两条真实流。
# 用法：在仓库根目录执行  gsb1109-62785/run.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${ROOT_DIR}"

export BUNDLE_GEMFILE="${ROOT_DIR}/.gsb/Gemfile"
export BUNDLE_PATH="${ROOT_DIR}/.gems"

echo "== [1/2] 旧两层 vs 候选一层：忠实回放与等价门 =="
bundle exec ruby "${SCRIPT_DIR}/replay.rb"

echo
echo "== [2/2] 本机两条流配对记录（真实配置/插件驱动，shared 与 independent 两种 aux 拓扑） =="
bundle exec ruby "${SCRIPT_DIR}/run_local_streams.rb"

echo
echo "全部复验通过。证据见 gsb1109-62785/evidence/"
