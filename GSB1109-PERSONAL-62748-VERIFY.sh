#!/usr/bin/env bash
# Top-level entry point for the GSB1109-PERSONAL-62748 DICOM review package.
# Runs the full deterministic pipeline: build DICOM volumes + signed binding,
# solve the minimum attachment count and conflict ledger, reopen with both
# reviewer endpoints, and run the acceptance test suite.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec bash "$HERE/task_62748/run_all.sh"
