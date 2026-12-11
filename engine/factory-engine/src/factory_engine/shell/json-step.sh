#!/usr/bin/env bash
# Usage: json-step.sh <command> [args...]
# Runs a 1.x script that prints plain text (test-integrity.sh, for one) as a shell step: stdout and
# stderr become the step's `log`, exit 0 is outcome `ok`, anything else outcome `failed`.
set -uo pipefail
log=$("$@" 2>&1)
rc=$?
outcome=ok
[ "$rc" -eq 0 ] || outcome=failed
python3 -c 'import json, sys; print(json.dumps({"outcome": sys.argv[1], "log": sys.argv[2]}))' \
  "$outcome" "$log"
