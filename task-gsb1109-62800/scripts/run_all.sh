#!/usr/bin/env bash
# GSB1109-PERSONAL-62800 end-to-end pipeline:
#   1. build the two source 856s and the month-end combined 856 from evidence
#   2. run the Stupidedi HL parent-pointer acceptance audit (25 checks)
#   3. render the readable 856 <-> original-label comparison
#   4. exercise the repo's own bin/edi-pp against the combined archive
#
# Usage:  bash task-gsb1109-62800/scripts/run_all.sh
# Exit status is non-zero if any acceptance check fails.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PACKAGE_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
WORKSPACE_ROOT="$(cd "${PACKAGE_ROOT}/.." && pwd)"

RUBY="${RUBY:-ruby}"
GEM_HOME="${WORKSPACE_ROOT}/.gems/ruby/4.0.0"
RUBY_GEM_DIR="$("${RUBY}" -e 'print Gem.default_dir')"
export GEM_HOME
export GEM_PATH="${GEM_HOME}:${RUBY_GEM_DIR}"
export BUNDLE_GEMFILE="${WORKSPACE_ROOT}/.gsb/Gemfile"
export LANG="${LANG:-en_US.UTF-8}"

cd "${PACKAGE_ROOT}"
mkdir -p edi reports logs

echo "== [1/4] build 856 files from evidence/shipment-plan.json =="
"${RUBY}" scripts/build_package.rb 2>&1 | tee logs/build.log

echo "== [2/4] Stupidedi acceptance audit (HL parent pointers / seal quantities / anchors / conflict) =="
"${RUBY}" scripts/verify_with_stupidedi.rb 2>&1 | tee logs/verify.log

echo "== [3/4] render readable 856 and label comparison =="
"${RUBY}" scripts/render_comparison.rb 2>&1 | tee logs/render.log

echo "== [4/4] Stupidedi bin/edi-pp opens the combined archive =="
"${RUBY}" "${WORKSPACE_ROOT}/bin/edi-pp" --format tree \
  edi/combined-month-end.856.edi > logs/edi-pp-tree.log 2> logs/edi-pp-tree.err || {
    echo "edi-pp tree failed; see logs/edi-pp-tree.err" >&2; exit 1; }
"${RUBY}" "${WORKSPACE_ROOT}/bin/edi-pp" --format x12 \
  edi/combined-month-end.856.edi > logs/edi-pp-roundtrip.edi 2> logs/edi-pp-x12.err || {
    echo "edi-pp x12 round-trip failed; see logs/edi-pp-x12.err" >&2; exit 1; }
echo "edi-pp tree -> logs/edi-pp-tree.log ; x12 round-trip -> logs/edi-pp-roundtrip.edi"
tail -2 logs/edi-pp-x12.err 2>/dev/null || true

echo ""
echo "ALL STAGES OK. Key deliverables:"
echo "  edi/combined-month-end.856.edi          month-end combined 856 (Stupidedi-parseable)"
echo "  edi/asn-batch-a-old.856.edi            old handover batch A source 856 (own HL seq)"
echo "  edi/asn-batch-b-new.856.edi            new handover batch B source 856 (own HL seq)"
echo "  reports/combined-856-readable.txt       human-readable decoded 856 tree"
echo "  reports/856-vs-labels.md               readable 856 <-> original label comparison"
echo "  reports/audit-report.md                 25-check Stupidedi audit report"
echo "  reports/conflict-report.md              CF-62800-01 conflict located at old segment"
echo "  logs/audit-result.json                 machine-readable audit results"
