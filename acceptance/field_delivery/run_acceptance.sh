#!/bin/sh
# GSB1109-PERSONAL-59328 验收场景入口：重置小样并完整重放。
set -eu
cd "$(dirname "$0")"
exec ruby run_acceptance.rb "$@"
