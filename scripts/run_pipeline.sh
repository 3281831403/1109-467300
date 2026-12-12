#!/usr/bin/env bash
# 一键复现整个恢复与验收流水线。
# 用法：bash scripts/run_pipeline.sh
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== 1/4 构建交付 PGN / 清单 / 台账 / 无关棋谱包 =="
python3 scripts/build_delivery.py

echo "== 2/4 旧读取提前结束对照 =="
python3 scripts/old_reader_demo.py >/dev/null

echo "== 3/4 增量前缀查询对照 =="
python3 scripts/incremental_demo.py >/dev/null

echo "== 4/4 单元测试 + 15 项验收闸门 =="
python3 -m unittest tests.test_recovery -v 2>&1 | tee deliverables/verification/unittest.log
python3 scripts/verify_delivery.py

echo "流水线完成：deliverables/ACCEPTANCE_REPORT.md"
