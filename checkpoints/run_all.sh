#!/usr/bin/env bash
# Run the eight milestone checkpoints independently.
#   reference mode (default): materialize solution/reference into a temp tree, expect 8/8 PASS
#   --initial: run against the untouched environment/ starter, expect only M0 to pass
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/.." && pwd)"
PY="${PYTHON:-}"
if [ -z "$PY" ]; then if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi; fi
initial=0
if [ "${1:-}" = "--initial" ]; then initial=1; fi
tmp=""
if [ "$initial" = "1" ]; then
  tree="$repo/environment"
else
  tmp="$(mktemp -d 2>/dev/null || mktemp -d -t velapay-cp)"
  trap 'rm -rf "$tmp"' EXIT
  "$PY" "$repo/verifier/grade.py" --materialize "$tmp/ref" >/dev/null || { echo "CHECKPOINTS CANNOT MATERIALIZE REFERENCE"; exit 1; }
  tree="$tmp/ref"
fi
pass=0
for m in m0 m1 m2 m3 m4 m5 m6 m7; do
  out="$("$PY" "$here/check.py" "$m" "$tree" 2>&1)"
  code=$?
  echo "$out"
  if [ "$code" -eq 0 ]; then pass=$((pass+1)); fi
done
if [ "$initial" = "1" ]; then
  if [ "$pass" -eq 1 ]; then echo "CHECKPOINTS INITIAL ok: only M0 passes (1/8)"; exit 0; fi
  echo "CHECKPOINTS INITIAL unexpected pass count $pass/8"; exit 1
fi
if [ "$pass" -eq 8 ]; then echo "CHECKPOINTS PASS 8/8"; exit 0; fi
echo "CHECKPOINTS FAIL $pass/8"; exit 1
