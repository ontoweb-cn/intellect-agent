#!/usr/bin/env bash
# Reproduce R-02 real loopback OAuth acceptance (TC-HRH-B3).
#
# 1. Runs the loopback pytest file through the canonical hermetic test wrapper.
# 2. Runs the standalone acceptance script, which prints protocol details and
#    writes r02_loopback_oauth_transcript.json.
#
# All output is teed to r02_loopback_e2e.log. Everything binds 127.0.0.1 on an
# ephemeral port; no public network, real credentials, or ~/.intellect state.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HERE/../../../.." && pwd)"
LOG="$HERE/r02_loopback_e2e.log"

cd "$REPO_ROOT"

{
  echo "== R-02 real loopback OAuth acceptance (TC-HRH-B3) =="
  echo "started_utc: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "repo_root: $REPO_ROOT"
  echo
  echo "-- 1/2 pytest regression via scripts/run_tests.sh --"
  scripts/run_tests.sh tests/tools/test_mcp_oauth_loopback_e2e.py -- -q
  echo
  echo "-- 2/2 standalone real HTTP protocol transcript --"
  if [ -x "$REPO_ROOT/.venv/bin/python" ]; then
    PY="$REPO_ROOT/.venv/bin/python"
  else
    PY="${PYTHON:-python3}"
  fi
  "$PY" "$HERE/r02_loopback_oauth_acceptance.py"
  echo
  echo "finished_utc: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "== result: PASSED =="
} 2>&1 | tee "$LOG"
